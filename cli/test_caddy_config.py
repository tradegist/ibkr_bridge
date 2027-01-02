"""Tests for the public Caddy's own config files under ``infra/caddy/``."""

import os
import unittest
import unittest.mock

from cli import PROJECT_DIR
from cli.core.deploy import _template_caddy_snippet

_CADDY_DIR = PROJECT_DIR / "infra" / "caddy"

# The public site blocks of this project: the file of each, by its address.
_PUBLIC_SITES = {
    "{$SITE_DOMAIN}": _CADDY_DIR / "Caddyfile",
    "{$VNC_DOMAIN}": _CADDY_DIR / "domains" / "ibkr-vnc.caddy",
}
_STRICT_TRANSPORT_SECURITY = 'Strict-Transport-Security "max-age=31536000"'
_VNC_SNIPPET = _CADDY_DIR / "domains" / "ibkr-vnc.caddy"
# Every IPv4 and every IPv6 address: what the VNC domain allows without VNC_ALLOWED_IPS.
_EVERYONE = "0.0.0.0/0 ::/0"


def _split_words_outside_comment(line: str) -> list[str]:
    """Return the words of a line of a Caddy config, up to its comment."""
    words = line.split()
    comment_start = next(
        (index for index, word in enumerate(words) if word.startswith("#")), len(words),
    )
    return words[:comment_start]


def _find_site_addresses(content: str) -> list[str]:
    """Return the address of each site block of a Caddy config."""
    addresses: list[str] = []
    depth = 0
    for line in content.splitlines():
        words = _split_words_outside_comment(line)
        if not words:
            continue
        if words[-1] == "{":
            if depth == 0 and len(words) > 1:
                addresses.append(" ".join(words[:-1]))
            depth += 1
        elif words == ["}"]:
            depth -= 1
    return addresses


def _find_site_header_directives(content: str, site_address: str) -> list[list[str]]:
    """Return the ``header`` directives that apply to every answer of a site.

    Each directive is the list of its operations, written as in the file:
    ``-Server``, or ``Name "value"``. A directive inside another block of the
    site (a ``handle``) applies to some answers only and is left out. One with
    a matcher keeps it in its operation, so it never reads as one without.
    """
    directives: list[list[str]] = []
    depth = 0
    operations_of_open_block: list[str] | None = None
    for line in content.splitlines():
        words = _split_words_outside_comment(line)
        if not words:
            continue
        if depth == 0:
            if words == [site_address, "{"]:
                depth = 1
            continue
        if words == ["}"]:
            depth -= 1
            if depth == 0:
                break
            if operations_of_open_block is not None:
                directives.append(operations_of_open_block)
                operations_of_open_block = None
        elif operations_of_open_block is not None:
            operations_of_open_block.append(" ".join(words))
        elif depth == 1 and words[0] == "header":
            if words[-1] == "{":
                operations_of_open_block = []
                depth += 1
            else:
                directives.append([" ".join(words[1:])])
        elif words[-1] == "{":
            depth += 1
    return directives


class TestFindSiteAddresses(unittest.TestCase):
    def test_finds_the_sites_and_not_their_inner_blocks(self) -> None:
        content = (
            "{\n\tadmin off\n}\n"
            "# commented.example.com {\n"
            "{$FIRST} {\n\thandle /a/* {\n\t\tabort\n\t}\n}\n"
            "import /etc/caddy/more/*.caddy\n"
            "b.example.com, c.example.com {\n}\n"
        )
        self.assertEqual(
            _find_site_addresses(content), ["{$FIRST}", "b.example.com, c.example.com"],
        )


class TestFindSiteHeaderDirectives(unittest.TestCase):
    def test_finds_a_line_and_a_block_of_the_site(self) -> None:
        content = (
            "example.com {\n"
            "\theader -Server # Not for us to tell.\n"
            "\theader {\n"
            '\t\tX-Frame-Options "DENY"\n'
            "\t\t# -Via\n"
            "\t\t-X-Powered-By\n"
            "\t}\n"
            "}\n"
        )
        self.assertEqual(
            _find_site_header_directives(content, "example.com"),
            [["-Server"], ['X-Frame-Options "DENY"', "-X-Powered-By"]],
        )

    def test_skips_what_does_not_apply_to_every_answer_of_the_site(self) -> None:
        content = (
            "{\n\theader -Global\n}\n"
            "other.example.com {\n\theader -Other\n}\n"
            "example.com {\n"
            "\t# header -Comment\n"
            "\thandle /api/* {\n"
            "\t\theader -Nested\n"
            "\t\theader {\n\t\t\t-NestedBlock\n\t\t}\n"
            "\t}\n"
            "\theader @hashed -Matched\n"
            "}\n"
            "header -After\n"
        )
        self.assertEqual(
            _find_site_header_directives(content, "example.com"), [["@hashed -Matched"]],
        )


class TestPublicSiteHeaders(unittest.TestCase):
    def test_every_site_of_the_project_is_checked(self) -> None:
        """A new site block needs the two headers too: list it in ``_PUBLIC_SITES``."""
        sites = [
            (address, path)
            for path in [_CADDY_DIR / "Caddyfile", *sorted(_CADDY_DIR.rglob("*.caddy"))]
            for address in _find_site_addresses(path.read_text())
            if not address.startswith("handle ")
        ]
        self.assertEqual(sites, list(_PUBLIC_SITES.items()))

    def test_browsers_are_told_to_use_https_only(self) -> None:
        """Caddy redirects HTTP to HTTPS and does not add the header by itself.

        For this host only: ``includeSubDomains`` or ``preload`` would bind
        the other projects under the parent domain. In a directive of its own:
        next to a deletion Caddy adds the header only when an answer is
        written, and an error that Caddy answers itself then lacks it.
        """
        for address, path in _PUBLIC_SITES.items():
            with self.subTest(site=address):
                directives = _find_site_header_directives(path.read_text(), address)
                self.assertIn([_STRICT_TRANSPORT_SECURITY], directives)

    def test_server_header_of_the_services_is_removed(self) -> None:
        """The services name what runs them and its version (``Python/3.x aiohttp/x``)."""
        for address, path in _PUBLIC_SITES.items():
            with self.subTest(site=address):
                directives = _find_site_header_directives(path.read_text(), address)
                self.assertIn(["-Server"], directives)


def _find_directive_depths(content: str, directive: str) -> list[int]:
    """Return how many blocks enclose each use of a directive in a Caddy config."""
    depths: list[int] = []
    depth = 0
    for line in content.splitlines():
        words = _split_words_outside_comment(line)
        if not words:
            continue
        if words[0] == directive:
            depths.append(depth)
        if words[-1] == "{":
            depth += 1
        elif words == ["}"]:
            depth -= 1
    return depths


class TestVncAllowList(unittest.TestCase):
    """``VNC_ALLOWED_IPS`` names who reaches the VNC domain, before any password."""

    def _template(self, **env_vars: str) -> list[list[str]]:
        """Return the lines of the snippet as shared mode deploys it, each as its words."""
        site = {"VNC_DOMAIN": "vnc.example.com", "VNC_BASIC_AUTH_USER": "admin",
                "VNC_BASIC_AUTH_HASH": "$2y$14$hash"}
        with unittest.mock.patch.dict(os.environ, {**site, **env_vars}, clear=True):
            content = _template_caddy_snippet(_VNC_SNIPPET)
        return [_split_words_outside_comment(line) for line in content.splitlines()]

    def test_address_outside_the_list_is_dropped(self) -> None:
        lines = [_split_words_outside_comment(line) for line in _VNC_SNIPPET.read_text().splitlines()]
        start = lines.index(["handle", "@outside", "{"])
        self.assertEqual(lines[start + 1:start + 3], [["abort"], ["}"]])

    def test_password_is_checked_for_an_allowed_address_only(self) -> None:
        """At the top of the site, Caddy runs ``basic_auth`` before ``handle`` and ``abort``.

        Each wrong password costs the droplet a bcrypt comparison, so one from
        an address that is not allowed must not get that far.
        """
        content = _VNC_SNIPPET.read_text()
        self.assertEqual(_find_directive_depths(content, "basic_auth"), [2])
        lines = [_split_words_outside_comment(line) for line in content.splitlines()]
        self.assertLess(lines.index(["handle", "@outside", "{"]), lines.index(["basic_auth", "{"]))

    def test_everyone_is_allowed_when_the_list_is_not_set_or_empty(self) -> None:
        everyone = ["@outside", "not", "remote_ip", *_EVERYONE.split()]
        self.assertIn(everyone, self._template())
        self.assertIn(everyone, self._template(VNC_ALLOWED_IPS=""))

    def test_list_replaces_the_default(self) -> None:
        lines = self._template(VNC_ALLOWED_IPS="203.0.113.7 2001:db8::/32")
        self.assertIn(["@outside", "not", "remote_ip", "203.0.113.7", "2001:db8::/32"], lines)

    def test_standalone_caddy_never_gets_an_empty_list(self) -> None:
        """With an empty variable Caddy ignores the default of the snippet and lets no one in."""
        compose = (PROJECT_DIR / "docker-compose.yml").read_text()
        self.assertIn(f"VNC_ALLOWED_IPS: ${{VNC_ALLOWED_IPS:-{_EVERYONE}}}", compose)
        self.assertIn(f"{{$VNC_ALLOWED_IPS:{_EVERYONE}}}", _VNC_SNIPPET.read_text())
