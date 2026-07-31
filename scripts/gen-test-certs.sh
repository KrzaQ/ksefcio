#!/bin/sh
# Generate self-signed certificates for the fake test identities in PLAN.md.
#
# KSeF's test environment accepts self-signed certs for XAdES authentication, and
# ksefcio accepts them when KSEFCIO_DEV=1. These are for api-test only — they
# carry randomly generated NIPs and will not authenticate anywhere real.
#
# RSA-2048 because the private key doubles as the AES-key unwrapping key
# (RSA-OAEP) in the browser. Unencrypted PKCS#8, which is what crypto.ts imports.
set -eu

OUT="${1:-test-certs}"
mkdir -p "$OUT"

# basicConstraints=CA:FALSE and keyUsage are not optional: KSeF rejects a cert
# that looks like a CA rather than an end-entity signing key with 21115
# "Nieprawidłowy certyfikat", and a bare `openssl req -x509` produces exactly
# that (CA:TRUE, no keyUsage).
gen() {
	name="$1"
	subj="$2"
	openssl req -x509 -newkey rsa:2048 -sha256 -days 730 -nodes \
		-keyout "$OUT/$name.key" -out "$OUT/$name.pem" \
		-subj "$subj" \
		-addext "basicConstraints=critical,CA:FALSE" \
		-addext "keyUsage=critical,digitalSignature,nonRepudiation,keyEncipherment" \
		2>/dev/null
	echo "  $OUT/$name.pem  $(openssl x509 -in "$OUT/$name.pem" -noout -subject | sed 's/^subject=//')"
}

echo "Generating test certificates in $OUT/"

# JDG — natural person, identified by NIP in serialNumber (TINPL-…).
gen test-jdg \
	"/C=PL/givenName=Marek/surname=Wisniewski/CN=Marek Wisniewski/serialNumber=TINPL-9910439312"

# Spółka — organization, identified by organizationIdentifier (VATPL-…, OID 2.5.4.97).
gen test-spzoo \
	"/C=PL/O=Kalina Systems sp. z o.o./CN=Kalina Systems sp. z o.o./organizationIdentifier=VATPL-9929215478"

echo
echo "Log in with the .pem as certificate and the .key as private key."
echo "Backend must run with KSEFCIO_DEV=1 (make dev-backend)."
