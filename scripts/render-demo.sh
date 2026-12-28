#!/usr/bin/env bash
# Build the README animations with VHS 2 and local, disposable Chrome profiles.
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/.." && pwd)
if [[ ${1:-} != --isolated ]]; then
    exec env -i PATH="$PATH" LANG=C.UTF-8 bash "$0" --isolated
fi

if [[ ! -x "$root/.venv/bin/chrome-cdp" ]]; then
    echo "Run uv sync before recording the demos." >&2
    exit 1
fi

step() {
    cat >>steps.tape <<TAPE
Type${4:-} 'chrome-cdp $1'
Sleep ${5:-250ms}
Enter
Wait+Screen /$2/
Wait+Line /^[$] *$/
Sleep $3
TAPE
}

# Operate the real viewer in another profile. Keep its URL out of the recording.
viewer_frame() {
    chrome-cdp shot --name reviewer "$1-view.png"
    ffmpeg -v error -i "$1-view.png" \
        -vf 'crop=576:704:0:0,scale=-2:600,pad=576:600:(ow-iw)/2:0:0x111827' "$1.png"
    touch "$1.mark"
}
review() {
    SECONDS=0
    until grep -qs '^viewer ' review.log; do
        (( SECONDS < 30 )) || return 1
        sleep .1
    done
    chrome-cdp open --name reviewer "$(awk '/^viewer / {print $2}' review.log)" --wait domcontentloaded >/dev/null
    chrome-cdp wait --name reviewer --js 'document.querySelector("#frame").naturalWidth > 0 && !document.querySelector("#handoff").hidden'
    viewer_frame 1a
    chrome-cdp press --name reviewer Tab --no-diff
    sleep .4
    viewer_frame 1b
    chrome-cdp fill --name reviewer --selector '#text-input' Designer --submit --no-diff
    chrome-cdp wait --js 'document.querySelector("[name=job]").value === "Designer"' --timeout 5
    # Let the viewer paint the updated frame before capturing it.
    sleep .6
    viewer_frame 1c
    sleep 1
    chrome-cdp click --name reviewer --selector '#handoff-done' --no-diff
}

cleanup() {
    if jobs -pr | grep -qx "$server"; then kill "$server"; fi
    wait "$server" || true
    if [[ -n ${reviewer:-} ]]; then chrome-cdp stop reviewer >/dev/null; fi
    chrome-cdp stop >/dev/null
}

out=$(mktemp -d)
trap 'rm -r "$out"' EXIT
trap 'wait; exit 130' INT TERM
workers=()
for scene in demo network handoff; do (
    work=$(mktemp -d "$out/$scene.XXXXXXXX")
    echo "Recording $scene in $work"
    cd "$work"
    mkdir bin site
    ln -s "$root/.venv/bin/chrome-cdp" bin/
    export HOME="$work" PATH="$work/bin:$PATH" CHROME_CDP_HOME="$work/state" CHROME_CDP_NAME=demo
    cp "$root/docs/demo.html" site/index.html
    cp "$root/docs/demo.tape" .
    python3 -um http.server 0 --bind 127.0.0.1 --directory site >server.log 2>&1 &
    server=$!
    trap cleanup EXIT
    trap 'exit 130' INT TERM
    chrome-cdp start --port 0 --viewport 576x700
    port=$(awk 'NR==1 {print $6}' server.log)
    [[ $port =~ ^[0-9]+$ ]] || { cat server.log >&2; exit 1; }
    url="http://127.0.0.1:$port/"
    if [[ $scene == network ]]; then url+="#network"; fi
    chrome-cdp open "$url" --snap

    # Mark the first frame after each command. Capture the page before the next prompt.
    cat >prompt.sh <<'PROMPT'
PS1='\[\e[1;38;2;110;180;255m\]$ '
PS0=$'\e[0m'
n=0
capture_page() {
    touch "$n.mark"
    chrome-cdp shot --selector main "$n.png" >/dev/null || exit 1
    (( n++ )) && echo
}
PROMPT_COMMAND=capture_page
PROMPT
    case "$scene" in
        demo)
            step 'snap -i' 'button "Save"' 1400ms @1ms 850ms
            step 'fill e1 Alice' 'filled' 1300ms
            step 'click e3 --stats' '# diff' 3100ms ;;
        network)
            step 'snap -i' 'button "Save"' 700ms @1ms 650ms
            step 'click e3' 'Save failed' 900ms
            step 'net --failed --type fetch' '501' 2300ms ;;
        handoff)
            chrome-cdp start reviewer --port 0 --viewport 576x840
            review &
            reviewer=$!
            step 'fill e1 Alice' 'filled' 700ms
            step 'handoff "Set the role" >review.log' 'handoff' 400ms
            step 'click e3' 'Profile saved' 2100ms ;;
    esac

    vhs demo.tape
    if [[ $scene == handoff ]]; then
        wait "$reviewer"
        grep -qx "handoff completed" review.log
    fi
    if grep -Eq 'token=|error:|/home/|/tmp/' transcript.ascii || [[ ! -s 3.png ]]; then
        echo "Check the recording for unexpected terminal output." >&2
        exit 1
    fi
    # Each VHS text frame uses the most recent page or viewer capture.
    for frame in frames/frame-text-*.png; do
        for mark in *.mark; do
            if [[ $frame -nt $mark ]]; then page=${mark%.mark}.png; fi
        done
        ln "$page" "page-${frame##*-}"
    done
    ffmpeg -v error -framerate 25 -i page-%05d.png -i terminal.gif \
        -filter_complex 'hstack=shortest=1,fps=25,split[a][b];[a]palettegen[p];[b][p]paletteuse=dither=none' "$out/$scene.gif"
    if [[ $scene == demo ]]; then
        ffmpeg -v error -i "$out/demo.gif" -pix_fmt yuv420p -crf 16 -movflags +faststart "$out/demo.mp4"
    fi
) &
    workers+=("$!")
done
# Let every scene finish cleanup before installing any output.
result=0
for worker in "${workers[@]}"; do wait "$worker" || result=1; done
if (( result )); then exit 1; fi
install -m 644 "$out/"*.gif "$out/demo.mp4" "$root/docs/"
