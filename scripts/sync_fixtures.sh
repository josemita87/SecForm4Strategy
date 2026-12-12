#!/usr/bin/env bash
# Move the preview fixtures between the site bucket and site/fixtures; they hold live account and score
# data, so they are never committed. Run it in your own terminal.
set -euo pipefail
cd "$(dirname "$0")/.."
export AWS_PROFILE="${AWS_PROFILE:-secform4}"
account=$(aws sts get-caller-identity --query Account --output text)
prefix="s3://secform4strategy-site-${account}/fixtures"
case "${1:-pull}" in
  pull) aws s3 sync "$prefix" site/fixtures --exact-timestamps; echo "Pulled into site/fixtures" ;;
  push) aws s3 sync site/fixtures "$prefix" --content-type application/json --cache-control no-cache
        echo "Pushed to $prefix" ;;
  *) echo "usage: $0 [pull|push]" >&2; exit 2 ;;
esac
