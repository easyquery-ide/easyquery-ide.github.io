#!/bin/sh
set -eu

private_dir=/var/lib/postgresql/certs
public_dir=/var/lib/postgresql/public-ca
mkdir -p "$private_dir" "$public_dir"

if [ ! -s "$private_dir/ca.crt" ]; then
    openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days 3650 \
        -keyout "$private_dir/ca.key" -out "$private_dir/ca.crt" \
        -subj "/CN=EasyQuery local development CA"
fi

if [ ! -s "$private_dir/server.crt" ]; then
    request_dir=$(mktemp -d)
    trap 'rm -rf "$request_dir"' EXIT
    openssl req -newkey rsa:3072 -nodes -sha256 \
        -keyout "$private_dir/server.key" -out "$request_dir/server.csr" \
        -subj "/CN=sample-source" -addext "subjectAltName=DNS:sample-source"
    printf 'subjectAltName=DNS:sample-source\n' > "$request_dir/server.ext"
    openssl x509 -req -sha256 -days 3650 -in "$request_dir/server.csr" \
        -CA "$private_dir/ca.crt" -CAkey "$private_dir/ca.key" -CAcreateserial \
        -extfile "$request_dir/server.ext" -out "$private_dir/server.crt"
fi

cp "$private_dir/ca.crt" "$public_dir/ca.crt"
chown -R postgres:postgres "$private_dir" "$public_dir"
chmod 0700 "$private_dir"
chmod 0600 "$private_dir/ca.key" "$private_dir/server.key"
chmod 0644 "$private_dir/ca.crt" "$private_dir/server.crt" "$public_dir/ca.crt"

exec docker-entrypoint.sh postgres \
    -c ssl=on \
    -c ssl_cert_file="$private_dir/server.crt" \
    -c ssl_key_file="$private_dir/server.key"
