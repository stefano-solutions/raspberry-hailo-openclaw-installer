"""Test package. No test may reach the internet: every request that does not go to
a local test server (127.0.0.1, localhost) runs into a closed local port and fails
at once."""

import os

for _var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
    os.environ[_var] = "http://127.0.0.1:9"
for _var in ("all_proxy", "ALL_PROXY"):
    os.environ.pop(_var, None)
for _var in ("no_proxy", "NO_PROXY"):
    os.environ[_var] = "127.0.0.1,localhost"
