#!/bin/sh
# DKMS build for the patched xe driver. Runs with cwd = DKMS build dir.
set -e
KSRC="$1"
D="$(cd "$(dirname "$0")" && pwd)"
for f in xe_trace.h xe_trace_bo.h xe_trace_guc.h xe_trace_lrc.h; do
    sed -i "s|@XEDIR@|$D|" "$D/$f"
done
sed -i "s|@I915DISPLAY@|$D/i915-display|" "$D/i915-display/intel_display_trace.h"
make -C "$KSRC" M="$D" modules -j"$(nproc)"
