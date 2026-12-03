#!/bin/bash
# Connects Thunderbird to the ThunderView bar widget:
#  1. registers host.py as the native-messaging host "kushpaffer_thunderview",
#     allowed only for the ThunderView Bridge extension;
#  2. packs the extension and drops it into the Thunderbird profile, where
#     Thunderbird offers to enable it at its next start.
# Run again after changing the extension. `install.sh --uninstall` undoes both.

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
host_name="kushpaffer_thunderview"
# Kept from the first version, so Thunderbird treats the rename as an update
# and doesn't ask for permission again.
ext_id="inbox-bridge@kushpaffer"
manifest_dir="$HOME/.mozilla/native-messaging-hosts"

tb_root=""
for dir in "$HOME/.config/thunderbird" "$HOME/.thunderbird"; do
  [[ -f $dir/profiles.ini ]] && { tb_root="$dir"; break; }
done
[[ -n $tb_root ]] || { echo "No Thunderbird profile found. Start Thunderbird once first." >&2; exit 1; }

# The profile this Thunderbird install starts with, else the one marked default.
profile="$(awk -F= '/^\[Install/{i=1} /^\[/{if($0!~/^\[Install/)i=0} i&&$1=="Default"{print $2; exit}' "$tb_root/profiles.ini")"
[[ -n $profile ]] || profile="$(awk -F= '/^Path=/{p=$2} /^Default=1/{print p; exit}' "$tb_root/profiles.ini")"
[[ $profile = /* ]] || profile="$tb_root/$profile"
[[ -d $profile ]] || { echo "Thunderbird profile not found: $profile" >&2; exit 1; }

if [[ ${1:-} == --uninstall ]]; then
  rm -f "$manifest_dir/$host_name.json" "$profile/extensions/$ext_id.xpi"
  echo "Removed. Thunderbird drops the extension at its next start."
  exit 0
fi

chmod +x "$here/host.py"
mkdir -p "$manifest_dir"
cat >"$manifest_dir/$host_name.json" <<EOF
{
  "name": "$host_name",
  "description": "ThunderView bar widget bridge",
  "path": "$here/host.py",
  "type": "stdio",
  "allowed_extensions": ["$ext_id"]
}
EOF

mkdir -p "$profile/extensions"
# Build in a private directory (mktemp -d is 0700) and install from there, so
# nobody else on the machine can swap the add-on between packing and copying.
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
(cd "$here/extension" && zip -q -X -r "$stage/$ext_id.xpi" manifest.json background.js)
install -m 644 "$stage/$ext_id.xpi" "$profile/extensions/$ext_id.xpi"

echo "Native host:  $manifest_dir/$host_name.json"
echo "Extension:    $profile/extensions/$ext_id.xpi"
if pgrep -x thunderbird >/dev/null || pgrep -f /opt/thunderbird/thunderbird >/dev/null; then
  echo "Restart Thunderbird, then allow \"ThunderView Bridge\" if it asks."
else
  echo "Start Thunderbird and allow \"ThunderView Bridge\" if it asks."
fi
