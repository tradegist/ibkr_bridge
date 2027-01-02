"""Tests that every container image is named by its digest, and its full version.

A tag such as ``3.11-slim`` moves, and a machine keeps the image it once
pulled under it: only a digest says which image runs. Dependabot proposes the
new versions, for the directories that ``.github/dependabot.yml`` lists.
"""

import re
import unittest
from pathlib import Path

from cli import PROJECT_DIR

_DEPENDABOT_FILE = PROJECT_DIR / ".github" / "dependabot.yml"
_COMPOSE_IMAGE = re.compile(r"^\s+image:\s*(\S+)", re.MULTILINE)
_DOCKERFILE_FROM = re.compile(
    r"^FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", re.MULTILINE | re.IGNORECASE,
)
# A name, a tag that starts with a full version, and the digest of the image.
# An image can leave the tag out (the digest alone says which one runs), but a
# tag that moves next to a digest would say something untrue after a while.
_VERSION_AND_DIGEST = (
    r"^[a-z0-9][a-z0-9._/-]*(?::\d+\.\d+\.\d+[A-Za-z0-9._-]*)?@sha256:[0-9a-f]{64}$"
)
_DEPENDABOT_ECOSYSTEM = re.compile(r'\s*- package-ecosystem: "([a-z-]+)"')
_DEPENDABOT_DIRECTORY = re.compile(r'\s*directory: "(/[^"]*)"')


def _find_dockerfiles() -> list[Path]:
    return sorted(
        path for parent in ("services", "infra")
        for path in (PROJECT_DIR / parent).rglob("Dockerfile*")
    )


def _find_dockerfile_images(dockerfile: str) -> list[str]:
    """Return the images a Dockerfile starts from, without its own earlier stages."""
    images: list[str] = []
    stages: set[str] = set()
    for image, stage in _DOCKERFILE_FROM.findall(dockerfile):
        if image not in stages:
            images.append(image)
        if stage:
            stages.add(stage)
    return images


def _find_images_by_file() -> dict[str, list[str]]:
    """Return the images each compose file and each Dockerfile names, by the file's path."""
    images = {
        path.name: _COMPOSE_IMAGE.findall(path.read_text())
        for path in sorted(PROJECT_DIR.glob("docker-compose*.yml"))
    }
    for path in _find_dockerfiles():
        images[str(path.relative_to(PROJECT_DIR))] = _find_dockerfile_images(path.read_text())
    return images


def _read_dependabot_entries(dependabot_file: str) -> set[tuple[str, str]]:
    """Return the package ecosystem and the directory of each entry of the file."""
    entries: set[tuple[str, str]] = set()
    ecosystem = ""
    for line in dependabot_file.splitlines():
        if started := _DEPENDABOT_ECOSYSTEM.fullmatch(line):
            ecosystem = started.group(1)
        elif directory := _DEPENDABOT_DIRECTORY.fullmatch(line):
            entries.add((ecosystem, directory.group(1)))
    return entries


class TestFindDockerfileImages(unittest.TestCase):
    def test_leaves_out_a_stage_of_the_same_file(self) -> None:
        dockerfile = (
            "ARG VERSION=1\n"
            "# FROM commented:1.0.0\n"
            "FROM builder:1.2.3 AS packages\n"
            "RUN echo FROM nothing\n"
            "FROM --platform=linux/amd64 tools:4.5.6 as tools\n"
            "FROM packages AS more\n"
            "FROM runtime:7.8.9\n"
            "COPY --from=packages /a /a\n"
        )
        self.assertEqual(
            _find_dockerfile_images(dockerfile), ["builder:1.2.3", "tools:4.5.6", "runtime:7.8.9"],
        )


class TestReadDependabotEntries(unittest.TestCase):
    def test_reads_the_directory_of_each_entry(self) -> None:
        dependabot_file = (
            "version: 2\nupdates:\n"
            '  - package-ecosystem: "docker"\n    directory: "/services/one"\n'
            '    labels:\n      - "dependencies"\n'
            '  - package-ecosystem: "pip"\n    directory: "/"\n'
        )
        self.assertEqual(
            _read_dependabot_entries(dependabot_file),
            {("docker", "/services/one"), ("pip", "/")},
        )


class TestContainerImages(unittest.TestCase):
    def test_every_image_names_its_digest_and_no_moving_tag(self) -> None:
        images_by_file = _find_images_by_file()
        self.assertEqual(len(images_by_file["docker-compose.yml"]), 4)
        self.assertEqual(len(images_by_file["services/bridge/Dockerfile"]), 1)
        self.assertEqual(len(images_by_file["infra/gateway-controller/Dockerfile"]), 2)
        for file, images in images_by_file.items():
            for image in images:
                with self.subTest(file=file, image=image):
                    self.assertRegex(image, _VERSION_AND_DIGEST)


class TestDependabotProposesNewImages(unittest.TestCase):
    """A pinned image that Dependabot does not read stays as it is for ever."""

    def setUp(self) -> None:
        self.entries = _read_dependabot_entries(_DEPENDABOT_FILE.read_text())

    def test_reads_the_compose_files(self) -> None:
        self.assertIn(("docker-compose", "/"), self.entries)

    def test_reads_every_directory_that_holds_a_dockerfile(self) -> None:
        for path in _find_dockerfiles():
            directory = "/" + str(path.parent.relative_to(PROJECT_DIR))
            with self.subTest(directory=directory):
                self.assertIn(("docker", directory), self.entries)
