#!/usr/bin/env bash
# Fetch and build the SDF3 command-line tools at the commit SafeSADF is tested
# with.
#
# Usage:  tools/build_sdf3.sh [PREFIX]
#
# PREFIX defaults to third_party/sdf3 in this repository. Afterwards it holds
#   PREFIX/src         the SDF3 sources at the pinned commit
#   PREFIX/build       the CMake build tree
#   PREFIX/bin         a link to the built tools (build/output/bin)
#   PREFIX/BUILD_INFO  commit, date and tool versions of the build
# SafeSADF finds the default PREFIX/bin by itself; for another PREFIX set
# SAFESADF_SDF3_BIN=PREFIX/bin.
#
# Environment variables:
#   JOBS          parallel compile jobs (default: number of CPUs)
#   SDF3_TARGETS  space-separated CMake targets to build (default: all tools)
#   LIBXML2_SO    path of the system libxml2 shared library, if not found
#   SDF3_URL      git URL of SDF3 (default: the TU/e repository on GitHub)
#
# Requirements: git, CMake >= 3.22, make, a C++17 compiler, and network access
# (SDF3's CMake configuration downloads two of its dependencies). With the
# libxml2 development package installed, SDF3 uses the system libxml2;
# otherwise it downloads and builds its own copy.
#
# SDF3 is distributed under the GNU GPL version 3. It is fetched and built
# here and called as an external program; it is not part of SafeSADF (see
# NOTICE).
set -euo pipefail

SDF3_URL=${SDF3_URL:-https://github.com/TUE-EE-ES/SDF3.git}
SDF3_COMMIT=7486f5b328c62a064de9ed30643b1fbfa54e542b   # 18 September 2025

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo=$(dirname "$here")
prefix=$(realpath -m "${1:-$repo/third_party/sdf3}")
src=$prefix/src
build=$prefix/build
jobs=${JOBS:-$(nproc 2>/dev/null || echo 2)}

die() { echo "build_sdf3: $*" >&2; exit 1; }
step() { echo "==> $*"; }

# --- prerequisites ----------------------------------------------------------
for tool in git cmake make c++; do
    command -v "$tool" >/dev/null 2>&1 || die "'$tool' not found on PATH"
done
cmake_version=$(cmake --version | head -n1 | awk '{print $3}')
if [ "$(printf '%s\n' 3.22 "$cmake_version" | sort -V | head -n1)" != 3.22 ]; then
    die "SDF3 needs CMake >= 3.22; found $cmake_version"
fi

# --- sources at the pinned commit -------------------------------------------
mkdir -p "$prefix"
if [ -e "$src" ] && [ ! -d "$src/.git" ]; then
    die "$src exists but is not a git checkout; remove it or choose another PREFIX"
fi
if [ "$(git -C "$src" rev-parse HEAD 2>/dev/null || true)" = "$SDF3_COMMIT" ]; then
    step "SDF3 sources already at $SDF3_COMMIT"
else
    step "fetching SDF3 $SDF3_COMMIT from $SDF3_URL"
    if [ ! -d "$src/.git" ]; then
        git init -q "$src"
        git -C "$src" remote add origin "$SDF3_URL"
    fi
    git -C "$src" fetch -q --depth 1 origin "$SDF3_COMMIT"
    git -C "$src" checkout -q --detach FETCH_HEAD
fi
[ "$(git -C "$src" rev-parse HEAD)" = "$SDF3_COMMIT" ] \
    || die "checked-out commit is not $SDF3_COMMIT"

# --- libxml2 link workaround -------------------------------------------------
# When SDF3 picks up the system libxml2, some of its executables are linked
# with "-lLibXml2" (the name of the CMake target it would otherwise build),
# and the link fails with "cannot find -lLibXml2". A directory holding a link
# libLibXml2.so to the system library, added to the linker search path,
# resolves that name.
libxml2=${LIBXML2_SO:-}
if [ -z "$libxml2" ] && command -v pkg-config >/dev/null 2>&1 \
        && pkg-config --exists libxml-2.0; then
    libxml2="$(pkg-config --variable=libdir libxml-2.0)/libxml2.so"
fi
if [ -z "$libxml2" ] || [ ! -e "$libxml2" ]; then
    libxml2=$(ldconfig -p 2>/dev/null | awk '$1 == "libxml2.so" {print $NF; exit}')
fi
linker_flags=()
if [ -n "$libxml2" ] && [ -e "$libxml2" ]; then
    mkdir -p "$prefix/linkfix"
    ln -sfn "$libxml2" "$prefix/linkfix/libLibXml2.so"
    linker_flags=("-DCMAKE_EXE_LINKER_FLAGS=-L$prefix/linkfix")
    step "system libxml2: $libxml2 (linked as libLibXml2.so)"
else
    libxml2="(none found; SDF3 builds its own)"
    step "no system libxml2 found; SDF3 will download and build its own"
fi

# --- configure and build ----------------------------------------------------
step "configuring in $build"
cmake -S "$src/sdf3" -B "$build" \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_POLICY_VERSION_MINIMUM=3.5 \
    -DCPM_SOURCE_CACHE="$prefix/cpm-cache" \
    "${linker_flags[@]}"

if [ -n "${SDF3_TARGETS:-}" ]; then
    step "building targets $SDF3_TARGETS with $jobs jobs"
    # shellcheck disable=SC2086  # the target list is meant to be split
    cmake --build "$build" -j "$jobs" --target $SDF3_TARGETS
else
    step "building all SDF3 tools with $jobs jobs"
    cmake --build "$build" -j "$jobs"
fi
ln -sfn build/output/bin "$prefix/bin"

# --- self-check --------------------------------------------------------------
# One actor with execution time 4 and a self-loop holding one token: the
# throughput is 1/4.
step "self-check"
check_dir=$(mktemp -d)
trap 'rm -rf "$check_dir"' EXIT
cat > "$check_dir/selfcheck.xml" <<'XML'
<?xml version="1.0"?>
<sdf3 type="fsmsadf" version="1.0">
  <applicationGraph name="selfcheck">
    <fsmsadf>
      <scenariograph name="g" type="g">
        <actor name="a" type="a"><port name="o" type="out" rate="1"/><port name="i" type="in" rate="1"/></actor>
        <channel name="c" srcActor="a" srcPort="o" dstActor="a" dstPort="i" initialTokens="1" persistentTokenNames="t"/>
      </scenariograph>
    </fsmsadf>
    <fsmsadfProperties>
      <scenarios>
        <scenario name="s" graph="g" reward="1">
          <actorProperties actor="a"><processor type="p" default="true"><executionTime time="4"/></processor></actorProperties>
        </scenario>
      </scenarios>
    </fsmsadfProperties>
    <fsm initialstate="q"><state name="q" scenario="s"><transition destination="q"/></state></fsm>
  </applicationGraph>
</sdf3>
XML
out=$("$prefix/bin/sdf3analyze-fsmsadf" --graph "$check_dir/selfcheck.xml" \
          --algo throughput-mpautomaton 2>&1) || die "self-check failed to run: $out"
echo "$out" | grep -Eq 'Throughput \(max-plus automaton\): +0\.25$' \
    || die "self-check: expected throughput 0.25, got: $out"

cat > "$prefix/BUILD_INFO" <<EOF
url      $SDF3_URL
commit   $SDF3_COMMIT
built    $(LC_ALL=C date -u +%Y-%m-%dT%H:%M:%SZ)
machine  $(uname -sm)
cmake    $cmake_version
compiler $(c++ --version | head -n1)
libxml2  $libxml2
EOF
step "done: tools in $prefix/bin"
