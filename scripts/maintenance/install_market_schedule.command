#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
exec /usr/bin/python3 -m private_accounts.market_launchd "${1:-install}"
