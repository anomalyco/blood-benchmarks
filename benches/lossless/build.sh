#!/usr/bin/env bash
# Run in an empty directory. Keep writes out of the pinned Blood checkout.
set -euo pipefail
paths=(std pkg/verify pkg/binfmt pkg/flac pkg/ffv1 apps/bbench)
rev=$(jq -er .blood.commit manifest.json)
if [[ -n ${BLOOD_ARCHIVE:-} ]]; then
    tar xf "$BLOOD_ARCHIVE" "${paths[@]}"
else
    git -C "${BLOOD_REPO:?set BLOOD_REPO or BLOOD_ARCHIVE}" archive "$rev" "${paths[@]}" | tar xf -
fi
# Check the extracted bytes too, including the runner and standard library.
sources=$(find "${paths[@]}" -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum)
[[ ${sources%% *} == "$(jq -er .blood.source_sha256 manifest.json)" ]] ||
    { printf 'Blood sources differ from %s\n' "$rev" >&2; exit 1; }

mkdir toolchain
cp "$BLOOD_BIN" toolchain/blood
printf '%s  toolchain/blood\n' "$(jq -er .blood.binary_sha256 manifest.json)" | sha256sum -c -
export BLOOD_TOOLCHAIN=local BLOOD_STD_STORE=0 BLOOD_OBJ_CACHE=0 BLOOD_CC="$CC" BLOOD_JOBS="$JOBS"
BLOOD_CPU=$(jq -er .blood.cpu manifest.json)
export BLOOD_CPU
mapfile -t flags < <(jq -er '.blood.flags[]' manifest.json)
(( ${#flags[@]} > 0 ))
cp -R "$SUITE/blood" .
cat >workspace.blood <<'EOF'
Workspace { members: ["std", "pkg/verify", "pkg/binfmt", "pkg/flac", "pkg/ffv1", "apps/bbench", "blood"] }
EOF
b=./toolchain/blood
"$b" --version
"$b" load --stage-only .
"$b" --frozen check blood/ pkg/flac/ pkg/ffv1/
"$b" --frozen lint --json blood/
for spec in 'lossless.main native' 'bbench.main bbench'; do
    "$b" --frozen build "${spec% *}" "${flags[@]}" -o "${spec#* }"
done
