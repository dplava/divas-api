import os, base64, json

resumptionToken = "eyJtZXRhZGF0YVByZWZpeCI6ICJkcGxhX21hcCIsICJzZXRTcGVjIjogIiIsICJmcm9tIjogIjE5NzAtMDEtMDEiLCAidW50aWwiOiAiMjAyNi0xMi0wMSIsICJlbmQiOiAxMDB9"

from generate_oai_xml import decode_resumptionToken

password = "digitalvirginias.org"
salt = "$2b$12$WLDRe6og68yRvTCMbqvLN"
kdf = Argon2id(
 salt=salt.encode("utf-8"),
 length=32,
 iterations=1,
 lanes=4,
 memory_cost=2**21
)

#print(salt)

key = base64.urlsafe_b64encode(kdf.derive(password.encode("utf-8")))
print(key)
fernet = Fernet(key)
encoded_token = fernet.encrypt(resumptionToken.encode())
print("Token:", encoded_token.decode("utf-8"))
print("Decoded message:", fernet.decrypt(encoded_token).decode())     