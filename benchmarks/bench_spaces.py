#!/usr/bin/env python3
"""Compare boto3 and the stdlib Spaces client against a local S3 endpoint.

This isolates client-side overhead (request construction, SigV4, transport, and
XML parsing) from DigitalOcean latency. It does not need cloud credentials.
Install boto3 only in the benchmark environment, not as a collection dependency.
"""

from __future__ import annotations

import argparse
import statistics
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import boto3
from botocore.config import Config

from ansible_collections.digitalocean.cloud.plugins.module_utils.spaces import Spaces


BUCKETS_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<ListAllMyBucketsResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
  <Owner><ID>benchmark-owner</ID><DisplayName>benchmark-owner</DisplayName></Owner>
  <Buckets>
    <Bucket><Name>benchmark-bucket</Name><CreationDate>2020-01-01T00:00:00.000Z</CreationDate></Bucket>
  </Buckets>
</ListAllMyBucketsResult>"""


class S3StubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.server.request_count += 1
        self.send_response(200)
        self.send_header("Content-Type", "application/xml")
        self.send_header("Content-Length", str(len(BUCKETS_XML)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(BUCKETS_XML)

    def log_message(self, *_args):
        pass


def time_round(operation, iterations):
    started = time.perf_counter()
    for _ in range(iterations):
        operation()
    return time.perf_counter() - started


def report(label, durations, iterations):
    median = statistics.median(durations)
    print(
        f"{label:10} median={median:.4f}s  "
        f"{median / iterations * 1000:.3f} ms/request  "
        f"{iterations / median:.1f} requests/s"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iterations", type=int, default=500)
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()

    server = ThreadingHTTPServer(("127.0.0.1", 0), S3StubHandler)
    server.request_count = 0
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}"

    boto_client = boto3.client(
        "s3",
        region_name="nyc3",
        endpoint_url=endpoint,
        aws_access_key_id="benchmark-access-key",
        aws_secret_access_key="benchmark-secret-key",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 1, "mode": "standard"},
        ),
    )
    stdlib_client = Spaces.__new__(Spaces)
    stdlib_client.name = None
    stdlib_client.region = "nyc3"
    stdlib_client.aws_access_key_id = "benchmark-access-key"
    stdlib_client.aws_secret_access_key = "benchmark-secret-key"
    stdlib_client.endpoint_url = endpoint

    boto_operation = boto_client.list_buckets
    stdlib_operation = stdlib_client.get

    try:
        # Warm both clients before collecting runs.
        for _ in range(20):
            boto_operation()
            stdlib_operation()

        boto_durations = []
        stdlib_durations = []
        operations = [("boto3", boto_operation), ("stdlib", stdlib_operation)]
        for round_number in range(args.rounds):
            # Alternate which client runs first to reduce order and warm-cache bias.
            round_operations = operations if round_number % 2 == 0 else operations[::-1]
            for label, operation in round_operations:
                duration = time_round(operation, args.iterations)
                if label == "boto3":
                    boto_durations.append(duration)
                else:
                    stdlib_durations.append(duration)
    finally:
        server.shutdown()
        server.server_close()

    print(f"Python: {__import__('sys').version.split()[0]}")
    print(f"boto3: {boto3.__version__}")
    print(f"Iterations per round: {args.iterations}; rounds: {args.rounds}")
    print("Endpoint: local HTTP mock; one ListBuckets response, no cloud latency")
    report("boto3", boto_durations, args.iterations)
    report("stdlib", stdlib_durations, args.iterations)
    print(
        f"stdlib speedup: {statistics.median(boto_durations) / statistics.median(stdlib_durations):.2f}x"
    )


if __name__ == "__main__":
    main()
