#!/bin/bash
set -euo pipefail
export LC_ALL=C
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
. /etc/os-release
if [[ $ID != ubuntu || $VERSION_ID != 24.04 ]]; then exit 43; fi
umask 077
stage=$(mktemp -d /var/tmp/asb-doctor.XXXXXXXX)
trap 'cd /; rm -rf -- "$stage"' EXIT
cd "$stage"
python3 -I -c "import xml.etree.ElementTree" || exit 44
gzip -dc > ubuntu.xml
echo 'a194696d464e7a8c3249e1e16c27245a2a5b91a8922e1190c787aed59cfff346  ubuntu.xml' | sha256sum --check --status
if command -v oscap >/dev/null; then
  scanner=$(command -v oscap)
else
  trap 'exit 42' ERR
  printf '%s\n' 'Preparing a temporary scanner from Ubuntu packages.' >&2
  chmod 711 "$stage"
  mkdir cache log
  export APT_CONFIG="$stage/apt.conf"
  cat > "$APT_CONFIG" <<EOF
Dir::Etc::parts "-";
Dir::Etc::main "-";
Dir::Cache "$stage/cache";
Dir::Log "$stage/log";
Acquire::Languages "none";
Acquire::Retries "1";
Acquire::http::Timeout "20";
EOF
  download_scanner() {
    apt-get -s --no-install-recommends install openscap-scanner > plan || return 1
    awk '/^Inst / {print $2}' plan > packages || return 1
    grep -qx openscap-scanner packages || return 1
    install -d -o _apt -m 700 "$repo" || return 1
    (cd "$repo" && xargs -a ../packages apt-get -qq download)
  }
  repo=packages-local
  if ! download_scanner; then
    # Lists can be missing or refer to packages the mirror has replaced.
    mkdir -p lists/partial
    chmod 711 lists
    chown _apt lists/partial
    echo "Dir::State::lists \"$stage/lists\";" >> "$APT_CONFIG"
    apt-get -qq -o APT::Update::Error-Mode=any update >&2
    repo=packages-fresh
    download_scanner || exit 42
  fi
  unset APT_CONFIG
  chmod 700 "$stage"
  for deb in "$repo"/*.deb; do dpkg-deb -x "$deb" ./tools; done
  scanner="$stage/tools/usr/bin/oscap"
  export LD_LIBRARY_PATH=$(find "$stage/tools/usr/lib" -type d | paste -sd: -)
  export OSCAP_OVAL_PROBE_DIR="$stage/tools/usr/libexec/openscap"
  export OSCAP_SCHEMA_PATH="$stage/tools/usr/share/openscap/schemas"
  export OSCAP_XSLT_PATH="$stage/tools/usr/share/openscap/xsl"
  export OSCAP_CPE_PATH="$stage/tools/usr/share/openscap/cpe"
  trap - ERR
fi
"$scanner" --version > version
rc=0
timeout 300 "$scanner" xccdf eval --profile xccdf_org.ssgproject.content_profile_cis_level1_server --results result.xml ubuntu.xml > scan.log 2> scan.err || rc=$?
echo "OpenSCAP exit $rc" >&2
if [ "$rc" != 0 ] && [ "$rc" != 2 ]; then exit 1; fi
python3 -I - <<'SUMMARY'
import xml.etree.ElementTree as ET, json
results=ET.parse("result.xml").findall('.//{*}TestResult')[-1]
checks = {}
for r in results.findall('{*}rule-result'):
    rule = r.get('idref')
    value = r.findtext('{*}result')
    if value == 'notselected':
        continue
    if rule in checks:
        raise ValueError("Duplicate rule")
    checks[rule] = value
with open('version') as source:
    version = source.readline().split()[-1]
print(json.dumps(dict(start=results.get('start-time'), end=results.get('end-time'),
                      scanner=version, checks=checks)))
SUMMARY
