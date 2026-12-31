#!/bin/sh
# Run the capability's tests inside its own image: the same Python and the
# same libraries it runs with.  Nothing here talks to a real account:
# IMAP, SMTP, the calendar and Selu's proxy are stand-ins inside the test
# process, and the tests refuse any connection that leaves it.
#
#   scripts/test.sh              build the image, run every test
#   scripts/test.sh tests.test_mail   run one module (arguments go to unittest)
set -eu

root="$(cd "$(dirname "$0")/.." && pwd)"
image="${PIM_TEST_IMAGE:-selu-cap-pim-icloud:test}"

docker build -q -t "$image" "$root/capabilities/pim/container" >/dev/null

if [ "$#" -eq 0 ]; then
    set -- discover -s tests -t .
fi

# The repository is mounted read-only; the generated gRPC stubs come from
# the image (/app), the code under test from the checkout.
docker run --rm \
    -v "$root:/repo:ro" \
    -w /repo/capabilities/pim/container \
    -e PYTHONPATH=/app:/tmp/dev \
    -e PYTHONDONTWRITEBYTECODE=1 \
    -e PIM_EXPECT_OCR=1 \
    --entrypoint sh \
    "$image" \
    -c 'pip install -q --disable-pip-version-check --target /tmp/dev -r requirements-dev.txt && python -m unittest "$@"' sh "$@"
