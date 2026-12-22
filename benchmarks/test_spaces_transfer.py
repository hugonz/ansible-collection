#!/usr/bin/env python3
"""Upload and download random objects through the collection's stdlib signer.

Set SPACES_REGION, SPACES_BUCKET, AWS_ACCESS_KEY_ID, and
AWS_SECRET_ACCESS_KEY in the environment. Objects are deleted after the test.
"""

from __future__ import annotations

import hashlib
import http.client
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from ansible_collections.digitalocean.cloud.plugins.module_utils.spaces import Spaces


CHUNK_SIZE = 8 * 1024 * 1024
OBJECT_SIZES = (
    ("small", 16 * 1024),
    ("medium", 8 * 1024 * 1024),
    ("large", 2 * 1024 * 1024 * 1024),
)


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as file_handle:
        while chunk := file_handle.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def create_random_file(path, size):
    remaining = size
    with path.open("wb") as file_handle:
        while remaining:
            chunk_size = min(CHUNK_SIZE, remaining)
            file_handle.write(os.urandom(chunk_size))
            remaining -= chunk_size


class SpacesTransferClient:
    def __init__(self, spaces):
        self.spaces = spaces

    def request(self, method, bucket, key, payload_hash=None, upload_path=None):
        url, headers = self.spaces._signed_request_parts(
            method,
            bucket=bucket,
            object_key=key,
            payload_hash=payload_hash,
        )
        parsed = urlsplit(url)
        connection_class = (
            http.client.HTTPSConnection
            if parsed.scheme == "https"
            else http.client.HTTPConnection
        )
        connection = connection_class(parsed.hostname, parsed.port, timeout=900)
        try:
            connection.putrequest(method, parsed.path, skip_accept_encoding=True)
            for header_name, value in headers.items():
                connection.putheader(header_name, value)
            if upload_path is not None:
                connection.putheader("Content-Length", str(upload_path.stat().st_size))
            connection.endheaders()

            if upload_path is not None:
                with upload_path.open("rb") as file_handle:
                    while chunk := file_handle.read(CHUNK_SIZE):
                        connection.send(chunk)

            response = connection.getresponse()
            if response.status >= 300:
                body = response.read(4096)
                raise RuntimeError(
                    f"S3 {method} failed with HTTP {response.status}: "
                    f"{body[:4096].decode('utf-8', errors='replace')}"
                )
            return connection, response
        except Exception:
            connection.close()
            raise

    def upload(self, bucket, key, path, payload_hash):
        connection, response = self.request(
            "PUT", bucket, key, payload_hash=payload_hash, upload_path=path
        )
        try:
            response.read()
            if response.status not in (200, 201):
                raise RuntimeError(f"S3 PUT failed with HTTP {response.status}")
        finally:
            response.close()
            connection.close()

    def download(self, bucket, key, path):
        connection, response = self.request("GET", bucket, key)
        try:
            if response.status != 200:
                raise RuntimeError(f"S3 GET failed with HTTP {response.status}")
            digest = hashlib.sha256()
            with path.open("wb") as file_handle:
                while chunk := response.read(CHUNK_SIZE):
                    digest.update(chunk)
                    file_handle.write(chunk)
            return digest.hexdigest()
        finally:
            response.close()
            connection.close()

    def delete(self, bucket, key):
        connection, response = self.request("DELETE", bucket, key)
        try:
            response.read()
            if response.status != 204:
                raise RuntimeError(f"S3 DELETE failed with HTTP {response.status}")
        finally:
            response.close()
            connection.close()


def main():
    region = os.environ.get("SPACES_REGION")
    bucket = os.environ.get("SPACES_BUCKET")
    access_key = os.environ.get("AWS_ACCESS_KEY_ID")
    secret_key = os.environ.get("AWS_SECRET_ACCESS_KEY")
    if not all((region, bucket, access_key, secret_key)):
        sys.exit(
            "Set SPACES_REGION, SPACES_BUCKET, AWS_ACCESS_KEY_ID, "
            "and AWS_SECRET_ACCESS_KEY in the environment."
        )

    spaces = Spaces.__new__(Spaces)
    spaces.name = None
    spaces.region = region
    spaces.aws_access_key_id = access_key
    spaces.aws_secret_access_key = secret_key
    spaces.endpoint_url = f"https://{region}.{Spaces.SPACES_TLD}"
    client = SpacesTransferClient(spaces)
    key_prefix = f"codex-transfer-check-{uuid.uuid4().hex}"
    completed_keys = []

    with tempfile.TemporaryDirectory(prefix="spaces-transfer-") as work_dir:
        work_path = Path(work_dir)
        try:
            print(f"Region: {region}; bucket: {bucket}")
            for label, size in OBJECT_SIZES:
                source = work_path / f"{label}.bin"
                downloaded = work_path / f"{label}.downloaded.bin"
                key = f"{key_prefix}/{label}.bin"
                print(f"Generating {label} object ({size} bytes)...", flush=True)
                create_random_file(source, size)
                expected_hash = sha256_file(source)

                upload_start = time.perf_counter()
                completed_keys.append(key)
                client.upload(bucket, key, source, expected_hash)
                upload_seconds = time.perf_counter() - upload_start

                download_start = time.perf_counter()
                actual_hash = client.download(bucket, key, downloaded)
                download_seconds = time.perf_counter() - download_start
                if actual_hash != expected_hash:
                    raise RuntimeError(f"SHA-256 mismatch for {label} object")
                if downloaded.stat().st_size != size:
                    raise RuntimeError(f"Size mismatch for {label} object")

                mib = size / (1024 * 1024)
                print(
                    f"{label}: size={size} bytes; sha256={expected_hash}; "
                    f"upload={upload_seconds:.2f}s "
                    f"({mib / upload_seconds:.2f} MiB/s); "
                    f"download={download_seconds:.2f}s "
                    f"({mib / download_seconds:.2f} MiB/s); verified=yes",
                    flush=True,
                )
        finally:
            cleanup_errors = []
            for key in completed_keys:
                try:
                    client.delete(bucket, key)
                    print(f"Deleted test object: {key}", flush=True)
                except Exception as error:
                    print(
                        f"Could not delete test object {key}: {error}",
                        file=sys.stderr,
                        flush=True,
                    )
                    cleanup_errors.append(key)
            if cleanup_errors:
                raise RuntimeError(
                    f"Could not delete {len(cleanup_errors)} generated test object(s)"
                )


if __name__ == "__main__":
    main()
