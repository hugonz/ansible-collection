# -*- coding: utf-8 -*-
# Copyright: (c) 2023, Mark Mercado <mmercado@digitalocean.com>
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import hashlib
import hmac
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from ansible.module_utils.common.text.converters import to_native
from ansible_collections.digitalocean.cloud.plugins.module_utils.common import (
    DigitalOceanCommonModule,
)


class Spaces(DigitalOceanCommonModule):
    SPACES_TLD = "digitaloceanspaces.com"
    SERVICE = "s3"
    ALGORITHM = "AWS4-HMAC-SHA256"

    def __init__(self, module):
        super().__init__(module)
        self.name = module.params.get("name")
        self.region = module.params.get("region")
        self.aws_access_key_id = module.params.get("aws_access_key_id")
        self.aws_secret_access_key = module.params.get("aws_secret_access_key")
        self.endpoint_url = f"https://{self.region}.{Spaces.SPACES_TLD}"

    def _signed_request_parts(
        self, method, bucket=None, object_key=None, payload_hash=None
    ):
        """Build a SigV4-signed URL and headers for an S3-compatible request."""
        if not self.aws_access_key_id or not self.aws_secret_access_key:
            raise ValueError(
                "aws_access_key_id and aws_secret_access_key are required for Spaces operations"
            )

        path = "/" if bucket is None else "/" + quote(bucket, safe="-_.~")
        if object_key is not None:
            path += "/" + quote(object_key, safe="/-_.~")
        url = self.endpoint_url + path
        parsed_url = urlsplit(url)
        host = parsed_url.netloc
        now = datetime.now(timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        if payload_hash is None:
            payload_hash = hashlib.sha256(b"").hexdigest()
        canonical_headers = (
            f"host:{host}\n"
            f"x-amz-content-sha256:{payload_hash}\n"
            f"x-amz-date:{amz_date}\n"
        )
        signed_headers = "host;x-amz-content-sha256;x-amz-date"
        canonical_request = "\n".join(
            [method, path, "", canonical_headers, signed_headers, payload_hash]
        )
        credential_scope = f"{date_stamp}/{self.region}/{Spaces.SERVICE}/aws4_request"
        string_to_sign = "\n".join(
            [
                Spaces.ALGORITHM,
                amz_date,
                credential_scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )
        date_key = hmac.new(
            ("AWS4" + self.aws_secret_access_key).encode("utf-8"),
            date_stamp.encode("utf-8"),
            hashlib.sha256,
        ).digest()
        region_key = hmac.new(
            date_key, self.region.encode("utf-8"), hashlib.sha256
        ).digest()
        service_key = hmac.new(
            region_key, Spaces.SERVICE.encode("utf-8"), hashlib.sha256
        ).digest()
        signing_key = hmac.new(service_key, b"aws4_request", hashlib.sha256).digest()
        signature = hmac.new(
            signing_key, string_to_sign.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        authorization = (
            f"{Spaces.ALGORITHM} Credential={self.aws_access_key_id}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )
        return url, {
            "Authorization": authorization,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }

    def _request(self, method, bucket=None):
        """Send one S3-compatible request signed with AWS Signature Version 4."""
        url, headers = self._signed_request_parts(method, bucket)
        request = Request(
            url,
            data=b"" if method == "PUT" else None,
            headers=headers,
            method=method,
        )
        try:
            with urlopen(request, timeout=60) as response:
                return response.status, response.read(), dict(response.headers.items())
        except HTTPError as err:
            return err.code, err.read(), dict(err.headers.items())

    @staticmethod
    def _error_metadata(status, body, headers):
        error = {
            "HTTPStatusCode": status,
            "HTTPHeaders": headers,
            "RetryAttempts": 0,
        }
        try:
            root = ElementTree.fromstring(body)
            request_id = root.findtext("{*}RequestId")
            host_id = root.findtext("{*}HostId")
            message = root.findtext("{*}Message") or root.findtext("{*}Code")
            if request_id:
                error["RequestId"] = request_id
            if host_id:
                error["HostId"] = host_id
            if message:
                error["Message"] = message
        except ElementTree.ParseError:
            if body:
                error["Message"] = body.decode("utf-8", errors="replace")
        return error

    def _send(self, method, bucket=None):
        try:
            status, body, headers = self._request(method, bucket)
        except (URLError, OSError, ValueError) as err:
            self.module.fail_json(msg=to_native(err))
        metadata = self._error_metadata(status, body, headers)
        return status, body, metadata

    def get(self):
        status, body, metadata = self._send("GET")
        if status != 200:
            self.module.fail_json(
                changed=False,
                msg=f"Failed to list Spaces in {self.region}",
                error=metadata,
            )
        try:
            root = ElementTree.fromstring(body)
            buckets = [
                bucket.findtext("{*}Name")
                for bucket in root.findall(".//{*}Buckets/{*}Bucket")
            ]
        except ElementTree.ParseError as err:
            self.module.fail_json(
                changed=False,
                msg=f"Failed to parse Spaces response in {self.region}: {err}",
            )
        spaces = [
            {
                "name": name,
                "region": self.region,
                "endpoint_url": self.endpoint_url,
                "space_url": f"https://{name}.{self.region}.{Spaces.SPACES_TLD}",
            }
            for name in buckets
            if name
        ]
        if self.name:
            spaces = [space for space in spaces if space["name"] == self.name]
        return spaces

    def create(self):
        status, _, metadata = self._send("PUT", self.name)
        if status == 200:
            return [
                {
                    "name": self.name,
                    "region": self.region,
                    "endpoint_url": self.endpoint_url,
                    "space_url": f"https://{self.name}.{self.region}.{Spaces.SPACES_TLD}",
                }
            ]
        self.module.fail_json(
            changed=False,
            msg=f"Failed to create Space {self.name} in {self.region}",
            error=metadata,
        )

    def delete(self):
        status, _, metadata = self._send("DELETE", self.name)
        if status == 204:
            return
        self.module.fail_json(
            changed=False,
            msg=f"Failed to delete Space {self.name} in {self.region}",
            error=metadata,
        )
