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
