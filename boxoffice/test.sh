#!/bin/bash
# Run the box office tests in the production image (same Python, same pinned
# packages), against a throwaway SQLite file, with Stripe and SendGrid stubbed.
# Needs Docker and network access (pip installs pytest + httpx in the container).
#   ./boxoffice/test.sh            all tests
#   ./boxoffice/test.sh -k portal  pytest arguments pass through
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
docker build -q -t bleu-boxoffice-test . >/dev/null
exec docker run --rm -v "$PWD:/app" -w /app bleu-boxoffice-test \
    sh -c 'pip install -q --root-user-action=ignore --disable-pip-version-check -r requirements-dev.txt && python -m pytest -q -p no:cacheprovider tests "$@"' sh "$@"
