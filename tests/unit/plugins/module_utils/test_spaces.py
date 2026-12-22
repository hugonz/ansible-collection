from datetime import datetime, timezone
from io import BytesIO
from urllib.error import HTTPError, URLError
from unittest.mock import patch

import pytest

from ansible_collections.digitalocean.cloud.plugins.module_utils.spaces import Spaces


class FakeResponse:
    def __init__(self, status, body=b"", headers=None):
        self.status = status
        self.body = body
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.body


class ModuleFailure(Exception):
    def __init__(self, result):
        super().__init__(result.get("msg"))
        self.result = result


class FakeModule:
    def fail_json(self, **kwargs):
        raise ModuleFailure(kwargs)


def make_spaces():
    spaces = Spaces.__new__(Spaces)
    spaces.name = None
    spaces.region = "nyc3"
    spaces.aws_access_key_id = "test-access-key"
    spaces.aws_secret_access_key = "test-secret-key"
    spaces.endpoint_url = "https://nyc3.digitaloceanspaces.com"
    spaces.module = FakeModule()
    return spaces


def test_request_signs_s3_request_with_sigv4():
    spaces = make_spaces()
    response = FakeResponse(200)

    with patch(
        "ansible_collections.digitalocean.cloud.plugins.module_utils.spaces.urlopen",
        return_value=response,
    ) as urlopen:
        status, body, _headers = spaces._request("DELETE", "my-space")

    request = urlopen.call_args.args[0]
    assert status == 200
    assert body == b""
    assert request.full_url == "https://nyc3.digitaloceanspaces.com/my-space"
    assert request.get_method() == "DELETE"
    assert request.get_header("Authorization").startswith("AWS4-HMAC-SHA256 ")
    assert request.get_header("X-amz-date")
    assert request.get_header("X-amz-content-sha256")


def test_request_uses_expected_sigv4_signature_for_fixed_timestamp():
    spaces = make_spaces()
    response = FakeResponse(200)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 21, 22, 30, 0, tzinfo=timezone.utc)

    with (
        patch(
            "ansible_collections.digitalocean.cloud.plugins.module_utils.spaces.datetime",
            FrozenDateTime,
        ),
        patch(
            "ansible_collections.digitalocean.cloud.plugins.module_utils.spaces.urlopen",
            return_value=response,
        ) as urlopen,
    ):
        spaces._request("GET")

    authorization = urlopen.call_args.args[0].get_header("Authorization")
    assert authorization == (
        "AWS4-HMAC-SHA256 Credential=test-access-key/20261221/nyc3/s3/aws4_request, "
        "SignedHeaders=host;x-amz-content-sha256;x-amz-date, "
        "Signature=a25441a510c463cb9a032dda5794c987d104186dd1704034ac240062e114f785"
    )


@pytest.mark.parametrize(
    "bucket, expected_path",
    [
        ("simple-bucket", "/simple-bucket"),
        ("bucket.name", "/bucket.name"),
        ("bucket with spaces", "/bucket%20with%20spaces"),
        ("bucket%name", "/bucket%25name"),
    ],
)
def test_request_escapes_bucket_path(bucket, expected_path):
    spaces = make_spaces()
    with patch(
        "ansible_collections.digitalocean.cloud.plugins.module_utils.spaces.urlopen",
        return_value=FakeResponse(204),
    ) as urlopen:
        spaces._request("DELETE", bucket)

    assert urlopen.call_args.args[0].full_url.endswith(expected_path)


def test_signed_request_parts_signs_object_path_and_content_hash():
    spaces = make_spaces()
    payload_hash = "a" * 64

    url, headers = spaces._signed_request_parts(
        "PUT", "my-space", "folder/file name.bin", payload_hash
    )

    assert url == (
        "https://nyc3.digitaloceanspaces.com/my-space/folder/file%20name.bin"
    )
    assert headers["x-amz-content-sha256"] == payload_hash
    assert "Signature=" in headers["Authorization"]


@pytest.mark.parametrize("missing", ["access", "secret", "both"])
def test_request_requires_both_credentials(missing):
    spaces = make_spaces()
    if missing in ("access", "both"):
        spaces.aws_access_key_id = None
    if missing in ("secret", "both"):
        spaces.aws_secret_access_key = None

    with pytest.raises(ValueError, match="aws_access_key_id and aws_secret_access_key"):
        spaces._request("GET")


def test_get_parses_and_filters_bucket_list():
    spaces = make_spaces()
    spaces.name = "second-space"
    spaces._send = lambda *_args: (
        200,
        b"""<ListAllMyBucketsResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
        <Buckets><Bucket><Name>first-space</Name></Bucket>
        <Bucket><Name>second-space</Name></Bucket></Buckets>
        </ListAllMyBucketsResult>""",
        {},
    )

    assert spaces.get() == [
        {
            "name": "second-space",
            "region": "nyc3",
            "endpoint_url": "https://nyc3.digitaloceanspaces.com",
            "space_url": "https://second-space.nyc3.digitaloceanspaces.com",
        }
    ]


def test_get_returns_all_namespaced_buckets_and_ignores_empty_names():
    spaces = make_spaces()
    spaces._send = lambda *_args: (
        200,
        b"""<ListAllMyBucketsResult xmlns="urn:test"><Buckets>
        <Bucket><Name>first</Name></Bucket><Bucket><Name /></Bucket>
        <Bucket><Name>last</Name></Bucket></Buckets></ListAllMyBucketsResult>""",
        {},
    )

    assert [space["name"] for space in spaces.get()] == ["first", "last"]


def test_get_returns_empty_list_when_no_buckets_exist():
    spaces = make_spaces()
    spaces._send = lambda *_args: (200, b"<Buckets />", {})

    assert spaces.get() == []


def test_get_fails_with_error_metadata_for_non_200_response():
    spaces = make_spaces()
    spaces._send = lambda *_args: (
        403,
        b"<Error><Code>AccessDenied</Code><Message>Denied</Message></Error>",
        {"HTTPStatusCode": 403, "Message": "Denied"},
    )

    with pytest.raises(ModuleFailure) as error:
        spaces.get()

    assert error.value.result["msg"] == "Failed to list Spaces in nyc3"
    assert error.value.result["error"]["HTTPStatusCode"] == 403


def test_get_fails_on_malformed_xml():
    spaces = make_spaces()
    spaces._send = lambda *_args: (200, b"<Buckets>", {})

    with pytest.raises(ModuleFailure, match="Failed to parse Spaces response"):
        spaces.get()


def test_error_metadata_extracts_s3_fields():
    metadata = Spaces._error_metadata(
        403,
        b"<Error><Code>AccessDenied</Code><Message>Denied</Message>"
        b"<RequestId>req-1</RequestId><HostId>host-1</HostId></Error>",
        {"server": "spaces"},
    )

    assert metadata == {
        "HTTPStatusCode": 403,
        "HTTPHeaders": {"server": "spaces"},
        "RetryAttempts": 0,
        "RequestId": "req-1",
        "HostId": "host-1",
        "Message": "Denied",
    }


def test_error_metadata_preserves_unstructured_error_body():
    metadata = Spaces._error_metadata(502, b"gateway unavailable", {})

    assert metadata["Message"] == "gateway unavailable"


def test_request_returns_http_error_status_and_body():
    spaces = make_spaces()
    error = HTTPError(
        spaces.endpoint_url + "/",
        403,
        "Forbidden",
        {"x-request-id": "req-1"},
        BytesIO(b"<Error><Code>AccessDenied</Code></Error>"),
    )
    with patch(
        "ansible_collections.digitalocean.cloud.plugins.module_utils.spaces.urlopen",
        side_effect=error,
    ):
        status, body, headers = spaces._request("GET")

    assert status == 403
    assert b"AccessDenied" in body
    assert headers["x-request-id"] == "req-1"


@pytest.mark.parametrize("method, status", [("PUT", 201), ("DELETE", 200)])
def test_create_and_delete_fail_on_unexpected_success_status(method, status):
    spaces = make_spaces()
    spaces.name = "my-space"
    spaces._send = lambda *_args: (status, b"", {"HTTPStatusCode": status})

    operation = spaces.create if method == "PUT" else spaces.delete
    with pytest.raises(ModuleFailure) as error:
        operation()

    assert error.value.result["error"]["HTTPStatusCode"] == status


@pytest.mark.parametrize("error", [URLError("offline"), OSError("connection reset")])
def test_send_reports_transport_errors(error):
    spaces = make_spaces()
    spaces._request = lambda *_args: (_ for _ in ()).throw(error)

    with pytest.raises(ModuleFailure) as result:
        spaces._send("GET")

    assert (
        str(error.reason if isinstance(error, URLError) else error)
        in result.value.result["msg"]
    )


def test_create_and_delete_accept_spaces_success_statuses():
    spaces = make_spaces()
    spaces.name = "my-space"
    spaces._send = lambda method, *_args: (
        200 if method == "PUT" else 204,
        b"",
        {},
    )

    assert spaces.create()[0]["name"] == "my-space"
    assert spaces.delete() is None
