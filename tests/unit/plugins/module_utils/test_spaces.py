from unittest.mock import patch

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


def make_spaces():
    spaces = Spaces.__new__(Spaces)
    spaces.name = None
    spaces.region = "nyc3"
    spaces.aws_access_key_id = "test-access-key"
    spaces.aws_secret_access_key = "test-secret-key"
    spaces.endpoint_url = "https://nyc3.digitaloceanspaces.com"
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
