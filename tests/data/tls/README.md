# Test-only TLS fixtures

Self-signed fixtures for the TLS backend tests. They are **not** used by the product and
their private keys protect nothing; they exist so that the tests do not need an `openssl`
binary at run time.

Generated on 2026-12-19 with OpenSSL 3.5.4 (prime256v1 keys):

| File | Meaning |
| --- | --- |
| `ca.pem`, `ca.key` | Test CA, valid 2026-2126, CA:TRUE pathlen:0 |
| `other-ca.pem`, `other-ca.key` | Unrelated CA for the wrong-trust-anchor tests |
| `server.key` | One shared server key (the variants below reuse it) |
| `server-chain.pem` | Leaf `CN=localhost` + CA, SAN `DNS:localhost, IP:127.0.0.1, IP:::1`, serverAuth |
| `server-combined.pem` | The same key followed by the chain (combined PEM, key before chain) |
| `wrong-host-chain.pem` | Leaf `CN=wrong.example`, SAN `DNS:wrong.example, IP:192.0.2.1`, signed by `ca` |
| `expired-chain.pem` | The valid leaf with notBefore 2020-01-01 and notAfter 2020-01-02 |
| `other-server-chain.pem` | The valid leaf signed by `other-ca` |
| `client.key`, `client-chain.pem` | Leaf `CN=protobench-client`, clientAuth, signed by `ca` |
| `encrypted-server.key` | `server.key` encrypted with password `test-pass-123` |

Generation outline (run in a POSIX shell with `openssl` on `PATH`):

```sh
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
  -keyout ca.key -out ca.pem -days 36500 -subj "/CN=ProtoBench Test CA" \
  -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
  -addext "keyUsage=critical,keyCertSign,cRLSign"
# request a leaf key and CSR, sign it with an extfile that carries SAN and EKU:
openssl x509 -req -in server.csr -CA ca.pem -CAkey ca.key -CAcreateserial \
  -out server.crt -days 36500 -extfile server.ext
cat server.crt ca.pem > server-chain.pem
cat server.key server.crt ca.pem > server-combined.pem
# expired leaf (OpenSSL 3.5):
openssl x509 -req -in server.csr -CA ca.pem -CAkey ca.key -CAcreateserial \
  -out expired.crt -not_before 20200101000000Z -not_after 20200102000000Z \
  -extfile server.ext
openssl pkey -in server.key -aes-256-cbc -passout pass:test-pass-123 -out encrypted-server.key
```
