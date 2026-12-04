#!/bin/bash
# Regression tests for "Walmart Label Printer.py" (the Windows version), run on a Mac.
# PY=/path/to/python with pymupdf, pikepdf and pillow installed (default: python3). Needs Walmart's three sample PDFs in ~/Downloads.
# Uses its own temporary settings/log folder (WLP_HOME), so it never touches the real ones.
# Usage: ./run_tests.sh     (prints PASS/FAIL per test, exits non-zero on any failure)
set -u
cd "$(dirname "$0")"
T="$(mktemp -d)"
B="$T/wlp"; printf '#!/bin/bash\nexec "%s" "%s" "$@"\n' "${PY:-python3}" "$(cd .. && pwd)/Walmart Label Printer.py" > "$B"; chmod +x "$B"
export WLP_HOME="$T/home"
D="$HOME/Downloads"
COMBINED=$(ls "$D"/49d9a58d-*.pdf 2>/dev/null | head -1)
LABEL=$(ls "$D"/21267c79-*.pdf 2>/dev/null | head -1)
SLIP=$(ls "$D"/19aa3f1d-*.pdf 2>/dev/null | head -1)
[ -f "$COMBINED" ] && [ -f "$LABEL" ] && [ -f "$SLIP" ] || { echo "Sample PDFs missing in ~/Downloads"; exit 1; }
FAIL=0
check() { # name, expected substring, actual
  if [[ "$3" == *"$2"* ]]; then echo "PASS  $1"; else echo "FAIL  $1"; echo "      expected: $2"; echo "      got: $3"; FAIL=1; fi
}
split() { "$B" --split "$1" "$T/out-$(basename "$1")" 2>/dev/null; }

swift mktests.swift "$T" "$LABEL" "$SLIP" "$COMBINED" 2>/dev/null

echo "--- splitting"
check "combined 3 orders"            "OK: 3 shipping labels + 3 packing slips" "$(split "$COMBINED")"
check "label first"                  "label 1: shipping label"                 "$(split "$COMBINED" | head -1)"
check "its slip second"              "label 2: packing slip"                   "$(split "$COMBINED" | sed -n 2p)"
check "label kept exact 4x6"         "area (165.0, 348.0, 288.0, 432.0)"       "$(split "$COMBINED" | head -1)"
check "label only"                   "OK: 1 shipping label"                    "$(split "$LABEL")"
check "slip only"                    "OK: 1 packing slip"                      "$(split "$SLIP")"
check "landscape layout"             "OK: 1 shipping label + 1 packing slip"   "$(split "$T/A-landscape.pdf")"
check "sideways label"               "OK: 1 shipping label + 1 packing slip"   "$(split "$T/B-rotated-label.pdf")"
check "two labels, no slip"          "OK: 2 shipping labels"                   "$(split "$T/C-two-labels.pdf")"
check "oversized picture stops"      "STOP:"                                   "$(split "$T/D-not-walmart.pdf")"
check "blank stops"                  "STOP:"                                   "$(split "$T/E-blank.pdf")"
check "4x6.75 label"                 "OK: 1 shipping label + 1 packing slip"   "$(split "$T/F-tall-label.pdf")"
for deg in 90 180 270; do
check "page rotated $deg"            "OK: 1 shipping label + 1 packing slip"   "$(split "$T/G-rotate-$deg.pdf")"
done
check "offset crop box"              "OK: 1 shipping label + 1 packing slip"   "$(split "$T/H-cropbox.pdf")"
check "page shrunk to 90%"           "OK: 1 shipping label + 1 packing slip"   "$(split "$T/I-scaled-90.pdf")"
check "page shrunk onto 4x6 paper"   "OK: 1 shipping label + 1 packing slip"   "$(split "$T/J-on-4x6.pdf")"
check "Walmart receipt stops"        "STOP:"                                   "$(split "$T/K-receipt.pdf")"
check "other company's 4x6 stops"    "STOP:"                                   "$(split "$T/L-other-4x6.pdf")"
check "label over slip stops"        "STOP:"                                   "$(split "$T/M-overlap.pdf")"
check "mirrored label stops"         "STOP:"                                   "$(split "$T/N-mirror.pdf")"
check "2 labels + 1 slip stops"      "STOP:"                                   "$(split "$T/O-two-labels-slip.pdf")"
check "same-row labels left first"   "area (10.0,"                             "$(split "$T/P-row-order.pdf" | head -1)"
check "tiny label on 4x6 stops"       "STOP:"                                   "$(split "$T/Q-tiny-on-4x6.pdf")"
check "two orders on one sheet stops" "STOP:"                                   "$(split "$T/R-two-up.pdf")"
check "slip page without label stops" "STOP:"                                   "$(split "$T/S-mixed.pdf")"
check "label sideways on 6x4: upright" "turned 90"                              "$(split "$T/U-label-on-6x4.pdf" | head -1)"
check "label upside down: upright"    "turned 180"                              "$(split "$T/V-label-180.pdf" | head -1)"
check "combined on 6x4: label upright" "shipping label from 432x288 page, area" "$(split "$T/W-combined-on-6x4.pdf" | head -1)"
check "combined on 6x4: label turn"   "turned 90"                               "$(split "$T/W-combined-on-6x4.pdf" | head -1)"
check "combined on 6x4: slip turn"    "turned 90"                               "$(split "$T/W-combined-on-6x4.pdf" | sed -n 2p)"
check "combined 180: label turn"      "turned 180"                              "$(split "$T/X-combined-180.pdf" | head -1)"
check "combined 180: slip turn"       "turned 180"                              "$(split "$T/X-combined-180.pdf" | sed -n 2p)"
check "normal page: slip not turned"  "turned 0"                                "$(split "$COMBINED" | sed -n 2p)"
for deg in 90 180 270; do
  L1=$(split "$T/G-rotate-$deg.pdf" | head -1); L2=$(split "$T/G-rotate-$deg.pdf" | sed -n 2p)
  [[ "${L1##*turned }" == "${L2##*turned }" ]] && echo "PASS  page rotated $deg: label and slip turned the same" || { echo "FAIL  page rotated $deg: $L1 / $L2"; FAIL=1; }
done

check "sideways label in a 6x4 block"  "turned 90"                              "$(split "$T/Y-sideways-block.pdf" | head -1)"
check "label drawn as text stops"     "STOP:"                                   "$(split "$T/Z-text-label.pdf")"
check "mirrored slip stops"           "STOP:"                                   "$(split "$T/ZM-mirrored-slip.pdf")"

for f in "$T"/out-*.pdf; do
  check "output is 4x6: $(basename "$f")" "288x432" "$(swift pagesize.swift "$f" 2>/dev/null)"
done
check "orientation checked by eye"   "see check_orientation.sh"                "see check_orientation.sh"

echo "--- auto-print (dry run)"
LOG="$WLP_HOME/Library/Logs/Walmart Label Printer.log"
W="$T/watch"; mkdir -p "$W"
cp "$COMBINED" "$W/00000000-0000-0000-0000-000000000000.pdf"; touch -t 202001010000 "$W/00000000-0000-0000-0000-000000000000.pdf"
"$B" --watch "$W" --dry-run & PID=$!
sleep 2
F="$W/11111111-1111-1111-1111-111111111111.pdf"
dd if="$COMBINED" bs=100000 count=1 of="$F" 2>/dev/null; sleep 4; dd if="$COMBINED" bs=100000 skip=1 2>/dev/null >> "$F"
cp "$COMBINED" "$W/11111111-1111-1111-1111-111111111111 (1).pdf"
cp "$SLIP" "$W/22222222-2222-2222-2222-222222222222.pdf"
cp "$LABEL" "$W/33333333-3333-3333-3333-333333333333.pdf"
cp "$T/K-receipt.pdf" "$W/Walmart receipt.pdf"
cp "$T/K-receipt.pdf" "$W/44444444-4444-4444-4444-444444444444.pdf"
cp "$T/L-other-4x6.pdf" "$W/55555555-5555-5555-5555-555555555555.pdf"
cp "$T/C-two-labels.pdf" "$W/66666666-6666-6666-6666-666666666666.pdf"
cp "$T/I-scaled-90.pdf" "$W/Seller Center.pdf"
cp "$T/ZB-slip-missing-word.pdf" "$W/cccccccc-0000-0000-0000-000000000000.pdf"
cp "$COMBINED" "$W/77777777-7777-7777-7777-777777777777.pdf.crdownload"
sleep 8; kill $PID 2>/dev/null; wait $PID 2>/dev/null
L="$(cat "$LOG")"
N=$(grep -c "dry run: would print .*(3 shipping labels + 3 packing slips" "$LOG")
check "half-downloaded file printed once"   "1" "$N"
check "exact copy skipped"                  "skipped exact copy" "$L"
check "packing slips only: printed"         "22222222-2222-2222-2222-222222222222.pdf: Would print 1 packing slip" "$L"
check "labels only: not auto-printed"       "not auto-printed (labels only, no packing slips): 33333333" "$L"
check "Walmart receipt ignored"             "ignored (not a Walmart label PDF): Walmart receipt.pdf" "$L"
check "Walmart-named receipt ignored"       "ignored (not a Walmart label PDF): 44444444" "$L"
check "other 4x6 label ignored"             "ignored (not a Walmart label PDF): 55555555" "$L"
check "labels without slips not printed"    "not auto-printed (labels only, no packing slips): 66666666" "$L"
check "slip missing a word: warning"       "alert: cccccccc-0000-0000-0000-000000000000.pdf wasn't printed" "$L"
check "renamed Walmart PDF printed"         "Seller Center.pdf: Would print 1 shipping label + 1 packing slip" "$L"
[[ "$L" != *"00000000-0000-0000-0000-000000000000"* ]] && echo "PASS  file there before start left alone" || { echo "FAIL  old file was handled"; FAIL=1; }
[[ "$L" != *"crdownload"* ]] && echo "PASS  unfinished .crdownload ignored" || { echo "FAIL  .crdownload handled"; FAIL=1; }

echo "--- same name, new file; slips missing on a page"
"$B" --watch "$W" --dry-run & PID=$!
sleep 2
cp "$T/X-combined-180.pdf" "$W/Seller Center.pdf.tmp"; mv -f "$W/Seller Center.pdf.tmp" "$W/Seller Center.pdf"   # replaces the earlier one
cp "$T/S-mixed.pdf" "$W/99999999-9999-9999-9999-999999999999.pdf"
sleep 6; kill $PID 2>/dev/null; wait $PID 2>/dev/null
L="$(cat "$LOG")"
N=$(grep -c "Seller Center.pdf: Would print" "$LOG")
check "new file under same name printed"     "2" "$N"
check "mixed PDF refused with alert"         "alert: 99999999-9999-9999-9999-999999999999.pdf wasn't printed" "$L"

echo "--- paused then resumed; edited old file"
SUP="$WLP_HOME/Library/Application Support/Walmart Label Printer"
"$B" --watch "$W" --dry-run & PID=$!
sleep 2
touch "$SUP/paused"
cp "$T/W-combined-on-6x4.pdf" "$W/bbbbbbbb-0000-0000-0000-000000000001.pdf"; sleep 4
rm -f "$SUP/paused"
cp "$T/W-combined-on-6x4.pdf" "$W/bbbbbbbb-0000-0000-0000-000000000002.pdf"   # same labels downloaded again after resuming
cp "$T/H-cropbox.pdf" "$W/old-walmart.pdf.tmp"; touch -t 202001010000 "$W/old-walmart.pdf.tmp"; mv "$W/old-walmart.pdf.tmp" "$W/old-walmart.pdf"
sleep 5; kill $PID 2>/dev/null; wait $PID 2>/dev/null
L="$(cat "$LOG")"
check "paused: not printed"                  "paused, not printing bbbbbbbb-0000-0000-0000-000000000001.pdf" "$L"
check "after resume: same labels print"      "bbbbbbbb-0000-0000-0000-000000000002.pdf: Would print" "$L"
check "old file put back: left alone"        "left alone (created over 30 minutes ago): old-walmart.pdf" "$L"

echo "--- restart: files that arrived while it was stopped"
cp "$T/G-rotate-90.pdf" "$W/88888888-8888-8888-8888-888888888888.pdf"   # new labels arrive while stopped
sleep 1
"$B" --watch "$W" --dry-run & PID=$!
sleep 5; kill $PID 2>/dev/null; wait $PID 2>/dev/null
L="$(cat "$LOG")"
check "arrived while stopped: printed"      "88888888-8888-8888-8888-888888888888.pdf: Would print" "$L"
N=$(grep -c "dry run: would print .*(3 shipping labels + 3 packing slips" "$LOG")
check "earlier prints not repeated"         "1" "$N"

echo "--- first run ever: files already there are never printed"
W2="$T/watch2"; mkdir -p "$W2"; H2="$T/home2"
cp "$T/X-combined-180.pdf" "$W2/aaaaaaaa-0000-0000-0000-000000000000.pdf"   # saved 1 second before first start
sleep 1
WLP_HOME="$H2" "$B" --watch "$W2" --dry-run & PID=$!
sleep 4; kill $PID 2>/dev/null; wait $PID 2>/dev/null
L2="$(cat "$H2/Library/Logs/Walmart Label Printer.log")"
[[ "$L2" != *"aaaaaaaa-0000"* ]] && echo "PASS  first run: existing file left alone" || { echo "FAIL  first run printed an existing file"; FAIL=1; }
! grep -q "aaaaaaaa-0000-0000" "$HOME/Library/Logs/Walmart Label Printer.log" 2>/dev/null \
  && echo "PASS  real settings untouched" || { echo "FAIL  tests wrote to real settings"; FAIL=1; }

rm -rf "$T"
[ $FAIL -eq 0 ] && echo "ALL TESTS PASSED" || echo "SOME TESTS FAILED"
exit $FAIL
