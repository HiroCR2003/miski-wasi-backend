"""Print a Web Push key pair for the server's private environment file."""

from base64 import urlsafe_b64encode

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat


def encode(data):
    return urlsafe_b64encode(data).decode("ascii").rstrip("=")


if __name__ == "__main__":
    private_key = ec.generate_private_key(ec.SECP256R1())
    private = private_key.private_bytes(Encoding.DER, PrivateFormat.PKCS8, NoEncryption())
    public = private_key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    print(f"WEB_PUSH_PUBLIC_KEY={encode(public)}")
    print(f"WEB_PUSH_PRIVATE_KEY={encode(private)}")
