# Spaces client benchmark

Run `python benchmarks/bench_spaces.py --iterations 500 --rounds 5` after
installing the collection development dependencies and `boto3` in the local
benchmark environment. The script uses fake credentials and a loopback HTTP
endpoint; it does not connect to DigitalOcean or AWS.

Each client lists the same one-bucket XML response. The measured time includes
request construction, SigV4 signing, local HTTP transport, and response
parsing. Results compare client-side overhead only; real service latency,
retries, TLS, and Spaces behavior will change end-to-end performance. Boto3 is
only needed to run the benchmark and is not added to the collection dependency
lists.

## Recorded result

The benchmark was run with Python 3.11.11 and boto3 1.40.69 on a loopback
HTTP endpoint, using 300 requests per client per round and 5 rounds:

| Client | Median per request | Median throughput |
| --- | ---: | ---: |
| boto3 | 5.701 ms | 175.4 requests/s |
| Standard library | 2.984 ms | 335.1 requests/s |

In this run, the standard-library implementation was 1.91x faster. Treat this
as a local comparison of client-side overhead, not an estimate of performance
against a live Spaces endpoint. Results can vary with the Python build and
machine; rerun the script above to compare on another environment.
