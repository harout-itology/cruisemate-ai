#!/bin/sh
# Downloads the free IP-to-country file (DB-IP Lite, CC BY 4.0) to data/geoip/.
# A new one comes out each month; last month's is used until it does.
set -eu
dir="$(dirname "$0")/../data/geoip"
mkdir -p "$dir"
year=$(date -u +%Y)
month=$(date -u +%m | sed 's/^0//')
if [ "$month" -eq 1 ]; then last="$((year - 1))-12"; else last=$(printf '%s-%02d' "$year" "$((month - 1))"); fi
for version in "$(printf '%s-%02d' "$year" "$month")" "$last"; do
  if curl -fsSL --max-time 120 -o "$dir/new.gz" "https://download.db-ip.com/free/dbip-country-lite-$version.mmdb.gz" \
    && gunzip -c "$dir/new.gz" > "$dir/new.mmdb"; then
    mv "$dir/new.mmdb" "$dir/country.mmdb"
    rm -f "$dir/new.gz"
    echo "Country file $version saved"
    exit 0
  fi
done
rm -f "$dir/new.gz" "$dir/new.mmdb"
echo "Could not download the country file" >&2
exit 1
