import socket
from unittest.mock import patch

import pytest

from services.url import UnsafeURLError, validate_url_safe


class TestValidateUrlSafe:
    def test_rejects_localhost(self):
        with pytest.raises(UnsafeURLError, match="private/reserved"):
            validate_url_safe("http://127.0.0.1/")

    def test_rejects_loopback_range(self):
        with pytest.raises(UnsafeURLError, match="private/reserved"):
            validate_url_safe("http://127.0.0.2/")

    def test_rejects_private_10_range(self):
        with pytest.raises(UnsafeURLError, match="private/reserved"):
            validate_url_safe("http://10.0.0.1/")

    def test_rejects_private_172_range(self):
        with pytest.raises(UnsafeURLError, match="private/reserved"):
            validate_url_safe("http://172.16.0.1/")

    def test_rejects_private_192_range(self):
        with pytest.raises(UnsafeURLError, match="private/reserved"):
            validate_url_safe("http://192.168.1.1/")

    def test_rejects_link_local(self):
        with pytest.raises(UnsafeURLError, match="private/reserved"):
            validate_url_safe("http://169.254.1.1/")

    def test_rejects_zero_address(self):
        with pytest.raises(UnsafeURLError, match="private/reserved"):
            validate_url_safe("http://0.0.0.0/")

    def test_rejects_ipv6_loopback(self):
        with pytest.raises(UnsafeURLError, match="private/reserved"):
            validate_url_safe("http://[::1]/")

    def test_rejects_dns_failure(self):
        with pytest.raises(UnsafeURLError, match="DNS resolution failed"):
            validate_url_safe("http://this-hostname-does-not-exist.invalid/")

    def test_rejects_empty_url(self):
        with pytest.raises(ValueError, match="Empty URL"):
            validate_url_safe("")

    def test_rejects_non_http_scheme(self):
        with pytest.raises(ValueError, match="Unsupported URL scheme"):
            validate_url_safe("ftp://example.com/")

    def test_rejects_no_hostname(self):
        with pytest.raises(ValueError, match="no hostname"):
            validate_url_safe("http:///path")

    @patch("services.url.socket.getaddrinfo")
    def test_passes_public_ip(self, mock_resolve):
        mock_resolve.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))
        ]
        result = validate_url_safe("http://example.com/")
        assert result == "http://example.com/"

    @patch("services.url.socket.getaddrinfo")
    def test_passes_multiple_public_ips(self, mock_resolve):
        mock_resolve.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.35", 0)),
        ]
        result = validate_url_safe("http://example.com/")
        assert result == "http://example.com/"

    @patch("services.url.socket.getaddrinfo")
    def test_rejects_if_any_ip_is_private(self, mock_resolve):
        mock_resolve.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("10.0.0.1", 0)),
        ]
        with pytest.raises(UnsafeURLError, match="private/reserved"):
            validate_url_safe("http://example.com/")

    @patch("services.url.socket.getaddrinfo")
    def test_dns_rebinding_rejected(self, mock_resolve):
        mock_resolve.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 0))
        ]
        with pytest.raises(UnsafeURLError, match="private/reserved"):
            validate_url_safe("http://attacker-controlled.com/")

    def test_passes_https_url(self):
        with patch("services.url.socket.getaddrinfo") as mock_resolve:
            mock_resolve.return_value = [
                (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))
            ]
            result = validate_url_safe("https://example.com/path?q=1")
            assert result == "https://example.com/path?q=1"

    def test_rejects_localhost_with_port(self):
        with pytest.raises(UnsafeURLError, match="private/reserved"):
            validate_url_safe("http://localhost:8080/")

    def test_rejects_localhost_ipv6_with_port(self):
        with pytest.raises(UnsafeURLError, match="private/reserved"):
            validate_url_safe("http://[::1]:8080/")

    @patch("services.url.socket.getaddrinfo")
    def test_passes_public_url_with_port(self, mock_resolve):
        mock_resolve.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))
        ]
        result = validate_url_safe("http://example.com:8080/path")
        assert result == "http://example.com:8080/path"

    @patch("services.url.socket.getaddrinfo")
    def test_mixed_case_hostname(self, mock_resolve):
        mock_resolve.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))
        ]
        result = validate_url_safe("http://EXAMPLE.COM/")
        assert result == "http://EXAMPLE.COM/"
        mock_resolve.assert_called_once()


class TestDnsCacheScoping:
    @patch("services.url.socket.getaddrinfo")
    def test_allow_private_cache_does_not_leak_to_strict_validation(self, mock_resolve):
        mock_resolve.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 0))
        ]
        assert validate_url_safe("http://localhost/", allow_private=True) == "http://localhost/"
        with pytest.raises(UnsafeURLError, match="private/reserved"):
            validate_url_safe("http://localhost/")


class TestMalformedUrlInputs:
    @pytest.mark.parametrize(
        "url",
        ["http://example.com:99999/", "http://example.com:notaport/", "http://[::1/"],
    )
    def test_malformed_url_raises_unsafe_url_error(self, url):
        with pytest.raises(UnsafeURLError):
            validate_url_safe(url)
