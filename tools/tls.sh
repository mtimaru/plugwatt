#!/usr/bin/env bash
# HTTPS for Grafana. Certificates and keys live in tls/ (private, ignored by Git).
#
#   tools/tls.sh csr [--rsa] [NAME|IP ...]
#       New private key and certificate request (CSR) for your own CA. Without
#       names, uses this machine's host name, full name and IPv4 address.
#   tools/tls.sh import CERT [CHAIN]
#       Install the certificate your CA returned, then switch Grafana to HTTPS.
#       CHAIN holds the intermediate and/or root certificates. PEM or DER.
#   tools/tls.sh import-pfx FILE.pfx
#       Same, from a PKCS#12 file (.pfx/.p12) that holds key, certificate and chain.
#   tools/tls.sh local-ca [NAME|IP ...]
#       No CA of your own? Creates a private one, limited to these names, and a
#       certificate from it. Import tls/ca.crt once on each device that opens Grafana.
#   tools/tls.sh status     what is installed, and until when
#   tools/tls.sh disable    back to plain HTTP (keeps the files)
#   tools/tls.sh enable     HTTPS again, with the certificate already installed
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
TLS=tls
DAYS=825
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT   # the most browsers accept for certificates from a private CA

die() { echo "Error: $*" >&2; exit 1; }
need_openssl() { command -v openssl >/dev/null || die "openssl is not installed"; }
need_docker() { docker compose ps >/dev/null 2>&1 || die "cannot reach Docker; is your user in the docker group?"; }

# ---------------------------------------------------------------- helpers

default_names() {
  local short full ip
  short=$(hostname -s 2>/dev/null || hostname)
  full=$(hostname -f 2>/dev/null || true)
  ip=$(ip -o route get 1.1.1.1 2>/dev/null | grep -oP 'src \K[0-9.]+' || true)
  printf '%s\n' "$short"
  [ -n "$full" ] && [ "$full" != "$short" ] && printf '%s\n' "$full"
  [ -n "$ip" ] && printf '%s\n' "$ip"
}

is_ip() { [[ $1 =~ ^[0-9]+(\.[0-9]+){3}$ || $1 == *:* ]]; }

# "a b 1.2.3.4" -> "DNS:a,DNS:b,IP:1.2.3.4"
san_list() {
  local out=() n
  for n in "$@"; do
    if is_ip "$n"; then out+=("IP:$n"); else out+=("DNS:$n"); fi
  done
  (IFS=,; echo "${out[*]}")
}

new_key() {   # new_key FILE [--rsa]
  if [ "${2:-}" = "--rsa" ]; then
    openssl genpkey -quiet -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "$1"
  else
    openssl genpkey -quiet -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$1"
  fi
}

pubkey_of_cert() { openssl x509 -in "$1" -noout -pubkey | openssl pkey -pubin -outform DER | sha256sum; }
pubkey_of_key() { openssl pkey -in "$1" -pubout -outform DER | sha256sum; }

to_pem() {   # to_pem IN OUT: accepts PEM or DER, writes PEM (all certificates in IN)
  if grep -q -- "-----BEGIN CERTIFICATE-----" "$1"; then
    sed -n '/-----BEGIN CERTIFICATE-----/,/-----END CERTIFICATE-----/p' "$1" > "$2"
  else
    openssl x509 -inform DER -in "$1" -out "$2" 2>/dev/null || die "$1 is neither a PEM nor a DER certificate"
  fi
}

# Grafana runs as its own user and reads the files through the PGID group (compose.yml).
fix_permissions() {
  local group; group=$(grep -oP '^PGID=\K[0-9]+' .env 2>/dev/null || id -g)
  chgrp "$group" "$TLS" "$TLS"/*.crt "$TLS"/*.key 2>/dev/null || true
  chmod 750 "$TLS"; chmod 640 "$TLS"/server.* "$TLS"/ca.crt 2>/dev/null || true
  chmod 600 "$TLS"/local-ca.key "$TLS"/pending.key 2>/dev/null || true
}

set_env() {   # set_env KEY VALUE in .env
  if grep -q "^$1=" .env; then sed -i "s|^$1=.*|$1=$2|" .env; else echo "$1=$2" >> .env; fi
}

grafana_url() {
  local port host
  port=$(grep -oP '^GRAFANA_PORT=\K[0-9]+' .env 2>/dev/null || echo 3000)
  host=$(openssl x509 -in "$TLS/server.crt" -noout -ext subjectAltName 2>/dev/null |
         grep -oP '(DNS:|IP Address:)\K[^,\s]+' | tail -1)
  echo "https://${host:-localhost}:$port"
}

restart_grafana() {
  # Recreate, not just "up": Grafana reads the certificate only when it starts.
  docker compose up -d --force-recreate grafana >/dev/null 2>&1 ||
    die "could not restart Grafana; try: docker compose up -d grafana"
  local port i served
  port=$(grep -oP '^GRAFANA_PORT=\K[0-9]+' .env 2>/dev/null || echo 3000)
  for i in $(seq 30); do
    if curl -fsS -m 3 -k "$1://127.0.0.1:$port/api/health" >/dev/null 2>&1; then
      if [ "$1" = https ]; then
        served=$(openssl s_client -connect "127.0.0.1:$port" </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha256 2>/dev/null)
        [ "$served" = "$(openssl x509 -in "$TLS/server.crt" -noout -fingerprint -sha256)" ] || {
          echo "Grafana answers, but not with the new certificate." >&2; return 1; }
      fi
      echo "Grafana is up on $1."; return 0
    fi
    sleep 2
  done
  echo "Grafana did not answer on $1 within a minute." >&2
  return 1
}

show_cert() {
  openssl x509 -in "$1" -noout -subject -issuer -enddate | sed -e 's/^notAfter=/valid until: /' -e 's/^/  /'
  echo "  names: $(openssl x509 -in "$1" -noout -ext subjectAltName 2>/dev/null | tail -n +2 | sed 's/^ *//')"
}

# Checks CERT against the key and the chain, then installs it and enables HTTPS.
install_cert() {   # install_cert CERT_PEM CHAIN_PEM_OR_EMPTY KEY
  local cert=$1 chain=$2 key=$3
  [ "$(pubkey_of_cert "$cert")" = "$(pubkey_of_key "$key")" ] ||
    die "the certificate does not belong to the key $key"
  openssl x509 -in "$cert" -noout -checkend 0 >/dev/null || die "the certificate has expired"
  openssl x509 -in "$cert" -noout -ext subjectAltName 2>/dev/null | grep -q . ||
    die "the certificate has no subject alternative names; browsers will reject it"
  if [ -n "$chain" ]; then
    if openssl verify -CAfile "$chain" "$cert" >/dev/null 2>&1; then
      echo "Chain verified up to its root."
    elif openssl verify -partial_chain -CAfile "$chain" "$cert" >/dev/null 2>&1; then
      echo "Chain verified (it has no root; devices must already trust the root)."
    else
      die "the certificate does not chain to the given CA certificates"
    fi
  else
    echo "No chain given: fine if your CA signs directly from a root your devices trust."
  fi

  cat "$cert" ${chain:+"$chain"} > "$TLS/server.crt.new"
  [ -n "$chain" ] && cp "$chain" "$TLS/ca.crt.new"
  [ "$key" = "$TLS/server.key" ] || cp "$key" "$TLS/server.key.new"
  # Keep what is there now, to put it back if Grafana does not come up.
  local f old_proto
  old_proto=$(grep -oP '^GRAFANA_PROTOCOL=\K\w+' .env 2>/dev/null || echo http)
  mkdir -p "$tmp/previous"
  for f in server.crt ca.crt server.key; do
    [ -f "$TLS/$f" ] && cp -p "$TLS/$f" "$tmp/previous/$f"
  done
  for f in server.crt ca.crt server.key; do
    [ -f "$TLS/$f.new" ] && mv "$TLS/$f.new" "$TLS/$f"
  done
  [ -n "$chain" ] || rm -f "$TLS/ca.crt"
  fix_permissions

  echo "Installed:"; show_cert "$TLS/server.crt"
  set_env GRAFANA_PROTOCOL https
  set_env GRAFANA_COOKIE_SECURE true
  if ! restart_grafana https; then
    echo "Putting the previous certificate back. Details: docker compose logs grafana" >&2
    rm -f "$TLS/server.crt" "$TLS/ca.crt" "$TLS/server.key"
    cp -p "$tmp/previous/"* "$TLS/" 2>/dev/null || true
    set_env GRAFANA_PROTOCOL "$old_proto"
    set_env GRAFANA_COOKIE_SECURE "$([ "$old_proto" = https ] && echo true || echo false)"
    restart_grafana "$old_proto" || true
    die "the new certificate was not installed"
  fi
  rm -f "$TLS/pending.key" "$TLS/pending.csr"
  echo "Open $(grafana_url)"
}

# ---------------------------------------------------------------- commands

cmd_csr() {
  need_openssl
  local rsa="" names=()
  [ "${1:-}" = "--rsa" ] && { rsa=--rsa; shift; }
  if [ $# -gt 0 ]; then names=("$@"); else mapfile -t names < <(default_names); fi
  mkdir -p "$TLS" && chmod 750 "$TLS"
  new_key "$TLS/pending.key" $rsa
  openssl req -new -key "$TLS/pending.key" -out "$TLS/pending.csr" \
    -subj "/CN=${names[0]}" -addext "subjectAltName=$(san_list "${names[@]}")"
  echo "Request written to $TLS/pending.csr for: ${names[*]}"
  echo "(Different names? Run again with them, e.g. tools/tls.sh csr grafana.home.lan 192.168.1.10)"
  echo
  echo "Send the request to your CA and ask for a TLS server certificate. Then:"
  echo "  tools/tls.sh import <certificate> [<CA chain>]"
  echo
  cat "$TLS/pending.csr"
}

cmd_import() {
  need_openssl; need_docker
  [ $# -ge 1 ] || die "usage: tools/tls.sh import CERT [CHAIN]"
  local key
  to_pem "$1" "$tmp/all.pem"
  # The first certificate is the server's; any others in the same file are chain.
  awk -v d="$tmp" '/-----BEGIN CERTIFICATE-----/ {n++} {print > (d "/" (n == 1 ? "cert.pem" : "extra.pem"))}' "$tmp/all.pem"
  [ -n "${2:-}" ] && to_pem "$2" "$tmp/chain.pem"
  [ -f "$tmp/extra.pem" ] && cat "$tmp/extra.pem" >> "$tmp/chain.pem"

  if [ -f "$TLS/pending.key" ] && [ "$(pubkey_of_cert "$tmp/cert.pem")" = "$(pubkey_of_key "$TLS/pending.key")" ]; then
    key=$TLS/pending.key
  elif [ -f "$TLS/server.key" ]; then
    key=$TLS/server.key   # a renewed certificate for the key in use
  elif [ -f "$TLS/pending.key" ]; then
    die "the certificate does not belong to the request in $TLS/pending.csr"
  else
    die "no key found: create a request first with tools/tls.sh csr"
  fi
  install_cert "$tmp/cert.pem" "$([ -s "$tmp/chain.pem" ] && echo "$tmp/chain.pem")" "$key"
}

cmd_import_pfx() {
  need_openssl; need_docker
  [ $# -eq 1 ] || die "usage: tools/tls.sh import-pfx FILE.pfx"
  local legacy=""
  read -r -s -p "Password of $1 (empty if none): " PFXPASS; echo
  export PFXPASS
  # Files from older Windows versions use ciphers OpenSSL 3 only reads in legacy mode.
  openssl pkcs12 -in "$1" -passin env:PFXPASS -nokeys -out /dev/null 2>/dev/null || legacy=-legacy
  openssl pkcs12 $legacy -in "$1" -passin env:PFXPASS -nocerts -nodes 2>/dev/null |
    openssl pkey -out "$tmp/key.pem" || die "wrong password, or no key in $1"
  openssl pkcs12 $legacy -in "$1" -passin env:PFXPASS -clcerts -nokeys -out "$tmp/cert.pem" 2>/dev/null
  openssl pkcs12 $legacy -in "$1" -passin env:PFXPASS -cacerts -nokeys -out "$tmp/chain.pem" 2>/dev/null || true
  unset PFXPASS
  to_pem "$tmp/cert.pem" "$tmp/cert1.pem"
  [ -s "$tmp/chain.pem" ] && to_pem "$tmp/chain.pem" "$tmp/chain1.pem"
  mkdir -p "$TLS" && chmod 750 "$TLS"
  install_cert "$tmp/cert1.pem" "$([ -s "$tmp/chain1.pem" ] && echo "$tmp/chain1.pem")" "$tmp/key.pem"
}

cmd_local_ca() {
  need_openssl; need_docker
  local names=() n constraints=()
  if [ $# -gt 0 ]; then names=("$@"); else mapfile -t names < <(default_names); fi
  mkdir -p "$TLS" && chmod 750 "$TLS"
  for n in "${names[@]}"; do
    if [[ $n =~ ^[0-9.]+$ ]]; then constraints+=("permitted;IP:$n/255.255.255.255")
    elif is_ip "$n"; then constraints+=("permitted;IP:$n/ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff")
    else constraints+=("permitted;DNS:$n"); fi
  done

  # The CA may only vouch for these names, so its key is useless for any other site.
  # A new set of names needs a new CA, and a new import on your devices.
  local want; want=$(IFS=,; echo "${constraints[*]}")
  if [ -f "$TLS/local-ca.key" ] && [ "$(cat "$TLS/local-ca.names" 2>/dev/null)" = "$want" ] &&
     openssl x509 -in "$TLS/local-ca.crt" -noout -checkend $((DAYS * 86400)) >/dev/null; then
    echo "Reusing the private CA in $TLS/ (same names)."
  else
    new_key "$TLS/local-ca.key"
    openssl req -x509 -new -key "$TLS/local-ca.key" -days 3650 -out "$TLS/local-ca.crt" \
      -subj "/CN=plugwatt private CA ($(hostname -s))" \
      -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
      -addext "keyUsage=critical,keyCertSign,cRLSign" \
      -addext "nameConstraints=critical,$want"
    echo "$want" > "$TLS/local-ca.names"
    echo "Created a private CA, valid for 10 years, limited to: ${names[*]}"
  fi

  new_key "$tmp/key.pem"
  openssl req -new -key "$tmp/key.pem" -subj "/CN=${names[0]}" -out "$tmp/req.csr"
  printf 'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=%s\n' \
    "$(san_list "${names[@]}")" > "$tmp/ext.cnf"
  openssl x509 -req -in "$tmp/req.csr" -CA "$TLS/local-ca.crt" -CAkey "$TLS/local-ca.key" \
    -days $DAYS -extfile "$tmp/ext.cnf" -out "$tmp/cert.pem" 2>/dev/null
  install_cert "$tmp/cert.pem" "$TLS/local-ca.crt" "$tmp/key.pem"
  echo
  echo "Trust $TLS/ca.crt once on each device that opens Grafana (see README, HTTPS)."
  echo "Its SHA-256 fingerprint, to compare when importing:"
  openssl x509 -in "$TLS/ca.crt" -noout -fingerprint -sha256 | cut -d= -f2
  echo "Renew before $(openssl x509 -in "$TLS/server.crt" -noout -enddate | cut -d= -f2) by running this again."
}

cmd_status() {
  local proto; proto=$(grep -oP '^GRAFANA_PROTOCOL=\K\w+' .env 2>/dev/null || echo http)
  echo "Grafana serves: $proto"
  if [ -f "$TLS/server.crt" ]; then
    echo "Certificate:"; show_cert "$TLS/server.crt"
    local end days
    end=$(openssl x509 -in "$TLS/server.crt" -noout -enddate | cut -d= -f2)
    days=$(( ($(date -d "$end" +%s) - $(date +%s)) / 86400 ))
    echo "  days left: $days"
    [ "$days" -lt 30 ] && echo "  Renew soon: tools/tls.sh csr, or tools/tls.sh local-ca."
  else
    echo "No certificate installed."
  fi
  [ -f "$TLS/pending.csr" ] && echo "A request is waiting for its certificate: $TLS/pending.csr"
  return 0
}

cmd_disable() {
  need_docker
  set_env GRAFANA_PROTOCOL http
  set_env GRAFANA_COOKIE_SECURE false
  restart_grafana http || die "Grafana did not come back; see: docker compose logs grafana"
  echo "Back to plain HTTP. The files in $TLS/ were kept; tools/tls.sh enable switches HTTPS on again."
}

cmd_enable() {
  need_openssl; need_docker
  [ -f "$TLS/server.crt" ] && [ -f "$TLS/server.key" ] || die "no certificate installed; use csr + import, or local-ca"
  openssl x509 -in "$TLS/server.crt" -noout -checkend 0 >/dev/null || die "the installed certificate has expired"
  fix_permissions
  set_env GRAFANA_PROTOCOL https
  set_env GRAFANA_COOKIE_SECURE true
  if ! restart_grafana https; then
    set_env GRAFANA_PROTOCOL http; set_env GRAFANA_COOKIE_SECURE false
    restart_grafana http || true
    die "Grafana could not start with HTTPS, so it stays on HTTP; see: docker compose logs grafana"
  fi
  echo "Open $(grafana_url)"
}

case "${1:-}" in
  csr) shift; cmd_csr "$@" ;;
  import) shift; cmd_import "$@" ;;
  import-pfx) shift; cmd_import_pfx "$@" ;;
  local-ca) shift; cmd_local_ca "$@" ;;
  status) cmd_status ;;
  disable) cmd_disable ;;
  enable) cmd_enable ;;
  *) awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; exit 1 ;;
esac
