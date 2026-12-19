"""Shared TLS setup, transport limits and response header checks."""
import ssl

CONNECT_TIMEOUT = 10.0
IO_TIMEOUT = 20.0
DEADLINE = 90.0
COUNT_RESPONSE_MAX = 4096


class TransportUnavailable(RuntimeError):
    """Sanitized error; the caller cannot infer a zero-cost outcome."""


def _tls_context():
    # Avoid create_default_context's optional SSLKEYLOGFILE environment behavior.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs(ssl.Purpose.SERVER_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def _header(response, name):
    values = [v.strip() for k,v in response.getheaders() if k.lower() == name]
    if len(values) > 1:
        raise TransportUnavailable('provider_response_unconfirmed')
    return values[0] if values else None
