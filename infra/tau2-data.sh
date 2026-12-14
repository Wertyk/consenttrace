#!/usr/bin/env bash
set -euo pipefail

commit=d92229001ad574251e4696545abcae1e74c3edaf
target=.tau2-data

verify_data() {
    local file
    for file in domains/retail/{db.json,policy.md,tasks.json,split_tasks.json} multilingual/en/pack.yaml; do
        test -s "$1/tau2/$file" || return 1
    done
}

if [[ -e "$target" ]]; then
    if [[ -f "$target/.revision" && "$(<"$target/.revision")" == "$commit" ]] && verify_data "$target"; then
        echo "Benchmark data ready in $target ($commit)"
        exit 0
    fi
    echo "Unexpected or incomplete $target. Move it aside before retrying." >&2
    exit 1
fi

stage=$(mktemp -d .tau2-download.XXXXXXXX)
trap 'rm -rf "$stage"' EXIT

# uv may already have fetched the exact GitHub tree for the installed wheel.
for checkout in "$(uv cache dir)"/git-*/checkouts/*/"${commit:0:7}"; do
    if [[ -d "$checkout" ]] && [[ "$(git -C "$checkout" rev-parse HEAD)" == "$commit" ]]; then
        git -C "$checkout" archive "$commit" data | tar -xf - -C "$stage"
        break
    fi
done
if [[ ! -d "$stage/data" ]]; then
    curl -fsSL --retry 3 "https://codeload.github.com/sierra-research/tau2-bench/tar.gz/$commit" \
        -o "$stage/source.tar.gz"
    tar -xzf "$stage/source.tar.gz" -C "$stage" --strip-components=1 "tau2-bench-$commit/data"
fi
verify_data "$stage/data"
echo "$commit" > "$stage/data/.revision"
mv "$stage/data" "$target"
echo "Prepared $target ($commit)"
