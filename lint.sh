#!/bin/sh
# Runs every linter: `sh lint.sh`. CI runs exactly this. Needs Python 3 (with venv) and Node.js; the linters themselves are
# fetched on first use, into a cache outside the checkout.
cd "$(dirname "$0")" || exit 1
ESLINT=eslint@10.17.0
venv="${XDG_CACHE_HOME:-$HOME/.cache}/homelab-ntp-lint"
[ -x "$venv/bin/python" ] || python3 -m venv "$venv" || exit 1
"$venv/bin/python" -m pip install --quiet --disable-pip-version-check -r requirements-lint.txt || exit 1

failed=""
run() { name=$1; shift; echo "== $name"; "$@" || failed="$failed $name"; }
run pyflakes   "$venv/bin/python" -m pyflakes .
run eslint     npx --yes "$ESLINT" static
run hadolint   "$venv/bin/hadolint" Dockerfile
run actionlint "$venv/bin/actionlint" -shellcheck="$venv/bin/shellcheck" .github/workflows/*.yml
run shellcheck "$venv/bin/shellcheck" lint.sh

if [ -n "$failed" ]; then echo "lint failed:$failed"; exit 1; fi
echo "lint passed"
