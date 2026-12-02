#!/bin/sh
# Regenerate the image's pinned dependencies, requirements.lock and requirements-cuda.lock,
# with uv. Only releases at least COOLDOWN_DAYS old (7 by default) are used, and a package's
# new major version only once it is MAJOR_COOLDOWN_DAYS old (30): a broken or malicious
# release usually comes to light and is pulled within days, before it could reach a hub, and
# a new major is where breaking changes go.
#
#   scripts/lock.sh            keep each package's pinned version where it still fits (after
#                              a change to pyproject.toml or requirements-cuda.in)
#   scripts/lock.sh --upgrade  move every package to its newest version past the cooldown
#
# A major is a version's first number, or its second in a 0.x one (0.13 to 0.14 may change
# anything, as semver allows); calendar versions (2026.11.20) have none. A package that would
# move to a higher major than requirements.lock has, one it doesn't resolve to yet with the
# MAJOR_COOLDOWN_DAYS cutoff, stays below it (a constraint such as smart-open<10, named at the
# top of requirements.lock). A major already in the lock stays. The CUDA lock's majors are
# pinned in requirements-cuda.in, and the rest by requirements.lock.
#
# The weekly workflow (.github/workflows/deps.yml) runs it with --upgrade. A security fix that
# can't wait goes in by hand: uv pip compile's --upgrade-package, without the cutoff.
#
# Needs uv (https://docs.astral.sh/uv/). Works with GNU or BSD date.
set -eu
cd "$(dirname "$0")/.."

days=${COOLDOWN_DAYS:-7}
major_days=${MAJOR_COOLDOWN_DAYS:-30}
python=3.13
ago() {
  date -u -d "$1 days ago" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null ||
    date -u -v-"$1"d +%Y-%m-%dT%H:%M:%SZ
}
cutoff=$(ago "$days")
major_cutoff=$(ago "$major_days")
upgrade=""
if [ "${1:-}" = "--upgrade" ]; then
  upgrade="--upgrade"
elif [ -n "${1:-}" ]; then
  echo "usage: scripts/lock.sh [--upgrade]" >&2
  exit 2
fi
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# The image's packages, for linux x86_64 and aarch64 (pyproject.toml, [tool.uv]
# environments). torch alone comes from PyTorch's CPU-only index ([tool.uv.sources]). That
# index gives no publish times, so the cutoff can't apply to torch; everything else comes
# from PyPI and keeps it. $1: the cutoff, $2: the lock to write (its pins are kept where they
# fit, without --upgrade), then any more of uv's options.
compile() {
  at=$1 out=$2
  shift 2
  # shellcheck disable=SC2086
  uv pip compile pyproject.toml --extra speech --extra talkback --extra doorbell --extra remote \
    --python-version "$python" --universal --no-header --annotation-style line \
    --emit-index-url --exclude-newer "$at" --exclude-newer-package torch=false \
    $upgrade "$@" -o "$out" --quiet
}

# The packages of lock $3 on a major too new, as constraints ("smart-open<10"): a major
# higher than in lock $1 (the one in use) and than in lock $2 (resolved with the major
# cutoff), or the package isn't in $2.
too_new() {
  for lock in "$1" "$2" "$3"; do
    sed -nE 's/^([A-Za-z0-9._-]+)==([^ ;]+).*/\1 \2/p' "$lock"
    echo "--"
  done | awk '
    function major(v, p) {
      split(v, p, ".")
      if (p[1] + 0 >= 1900) return ""
      return p[1] == "0" ? "0." p[2] : p[1]
    }
    function higher(a, b, x, y, i) {
      if (a == "" || b == "") return 0
      split(a, x, ".")
      split(b, y, ".")
      for (i = 1; i <= 2; i++) if (x[i] + 0 != y[i] + 0) return (x[i] + 0 > y[i] + 0)
      return 0
    }
    $0 == "--" { part++; next }
    part == 0 { used[$1] = $2; next }
    part == 1 { settled[$1] = $2; next }
    ($1 in used) && higher(major($2), major(used[$1])) &&
      (!($1 in settled) || higher(major($2), major(settled[$1]))) { print $1 "<" major($2) }
  '
}

# The lock in use, and what the packages resolve to with the major cutoff: a major in there
# is old enough.
if [ -f requirements.lock ]; then cp requirements.lock "$tmp/used.lock"; else : >"$tmp/used.lock"; fi
cp "$tmp/used.lock" "$tmp/settled.lock"
if ! compile "$major_cutoff" "$tmp/settled.lock"; then
  echo "scripts/lock.sh: the packages don't resolve from releases before $major_cutoff, so" \
    "new majors can't be told apart; MAJOR_COOLDOWN_DAYS=$days locks without holding them" >&2
  exit 1
fi
: >"$tmp/holds.txt"
held=""
for _ in 1 2 3; do
  compile "$cutoff" requirements.lock -c "$tmp/holds.txt"
  more=$(too_new "$tmp/used.lock" "$tmp/settled.lock" requirements.lock)
  if [ -z "$more" ]; then break; fi
  echo "$more" >>"$tmp/holds.txt"
  held="${held:+$held, }$(echo "$more" | paste -sd, - | sed 's/,/, /g')"
done
if [ -n "$more" ]; then
  echo "scripts/lock.sh: new majors still in after holding $held: $more" >&2
  exit 1
fi
# pip (the Dockerfile) finds torch's CPU build through PyTorch's page for torch alone, so
# nothing else comes from there. Every line's "sys_platform == 'linux'" says nothing in a
# Linux-only file. A held package's annotation names the hold, not the temporary file.
{
  echo "# Pinned dependencies for the gatekeeper image (Python $python, linux x86_64 + aarch64)."
  echo "# Made by scripts/lock.sh: releases from before $cutoff ($days-day cooldown)."
  if [ -n "$held" ]; then
    echo "# New majors held back until $major_days days old: $held."
  fi
  echo "# Don't edit by hand; change pyproject.toml, then run scripts/lock.sh."
  sed -e "s/ ; sys_platform == 'linux'\( \|$\)/\1/" \
    -e 's|^--index-url https://pypi.org/simple$|&\n--find-links https://download.pytorch.org/whl/torch/|' \
    -e 's|, -c [^ ]*holds\.txt$| (its new major held back)|' \
    requirements.lock
} >"$tmp/lock" && mv "$tmp/lock" requirements.lock

# The CUDA libraries for the GPU image (Dockerfile VARIANT=cuda), linux x86_64, with
# requirements.lock as constraints (without its --index-url lines, which uv doesn't take
# there) so the packages both have match.
grep -v '^--' requirements.lock >"$tmp/constraints.txt"
# shellcheck disable=SC2086
uv pip compile requirements-cuda.in -c "$tmp/constraints.txt" \
  --python-version "$python" --python-platform x86_64-manylinux_2_28 \
  --no-header --annotation-style line --exclude-newer "$cutoff" \
  $upgrade -o requirements-cuda.lock --quiet
{
  echo "# CUDA libraries for the GPU image (Dockerfile VARIANT=cuda), Python $python, linux x86_64."
  echo "# Made by scripts/lock.sh: releases from before $cutoff ($days-day cooldown)."
  echo "# Don't edit by hand; change requirements-cuda.in, then run scripts/lock.sh."
  sed 's|-c [^ ]*constraints\.txt|-c requirements.lock|' requirements-cuda.lock
} >"$tmp/cuda" && mv "$tmp/cuda" requirements-cuda.lock

echo "requirements.lock and requirements-cuda.lock: releases from before $cutoff" \
  "${held:+(new majors held back: $held)}"
