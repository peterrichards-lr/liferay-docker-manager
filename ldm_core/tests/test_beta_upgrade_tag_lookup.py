"""LDM-#2590: `--beta` finds a published release the release list omits.

On 2026-12-02 GitHub's ``GET /releases`` list did not contain v2.27.0-pre.11
for over 20 minutes after it was published, on page 1 or 2, while
``GET /releases/tags/v2.27.0-pre.11`` served it. ``check_for_updates`` read
only the list, so ``ldm system upgrade --beta`` offered pre.10.

The fake GitHub below answers by URL, as the real one does, so each test says
which endpoints hold which releases.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ldm_core.utils import check_for_updates

API = "https://api.github.com/repos/peterrichards-lr/liferay-docker-manager"


def release(tag, draft=False, asset=True):
    assets = (
        [{"name": "ldm-linux", "browser_download_url": f"https://dl/{tag}/ldm-linux"}]
        if asset
        else []
    )
    return {
        "tag_name": tag,
        "html_url": f"https://html/{tag}",
        "draft": draft,
        "prerelease": "-pre." in tag,
        "assets": assets,
    }


class FakeGitHub:
    def __init__(self, listed, tags, by_tag):
        self.listed = listed
        self.tags = tags
        self.by_tag = by_tag
        self.urls = []

    def get(self, url, **_kwargs):
        self.urls.append(url)
        response = MagicMock()
        response.headers = {}
        if url.startswith(f"{API}/releases?"):
            response.status_code = 200
            response.json.return_value = self.listed
        elif url == f"{API}/git/matching-refs/tags/v":
            response.status_code = 200
            response.json.return_value = [{"ref": f"refs/tags/{t}"} for t in self.tags]
        elif url.startswith(f"{API}/releases/tags/"):
            tag = url.rsplit("/", 1)[1]
            if tag in self.by_tag:
                response.status_code = 200
                response.json.return_value = self.by_tag[tag]
            else:
                response.status_code = 404
        else:
            response.status_code = 404
        return response

    def check(self, current="2.27.0-pre.9"):
        with (
            tempfile.TemporaryDirectory() as home,
            patch("pathlib.Path.home", return_value=Path(home)),
            patch("ldm_core.utils.sys.platform", "linux"),
            patch("requests.get", side_effect=self.get),
        ):
            return check_for_updates(current, force=True, pre_release=True)


PRE10 = release("v2.27.0-pre.10")
PRE11 = release("v2.27.0-pre.11")


class AReleaseMissingFromTheListIsFound(unittest.TestCase):
    def test_the_pre11_case(self):
        """Listed: pre.10 down. Tagged and published: pre.11."""
        github = FakeGitHub(
            listed=[PRE10, release("v2.27.0-pre.9")],
            tags=["v2.27.0-pre.9", "v2.27.0-pre.10", "v2.27.0-pre.11"],
            by_tag={"v2.27.0-pre.11": PRE11, "v2.27.0-pre.10": PRE10},
        )
        version, url = github.check()
        self.assertEqual(version, "2.27.0-pre.11")
        self.assertEqual(url, "https://dl/v2.27.0-pre.11/ldm-linux")

    def test_tags_are_ranked_as_versions_not_text(self):
        """pre.10 sorts below pre.9 as text; it must not be skipped as older."""
        github = FakeGitHub(
            listed=[release("v2.27.0-pre.8")],
            tags=["v2.27.0-pre.8", "v2.27.0-pre.9", "v2.27.0-pre.10"],
            by_tag={"v2.27.0-pre.9": release("v2.27.0-pre.9"), "v2.27.0-pre.10": PRE10},
        )
        version, _ = github.check(current="2.27.0-pre.8")
        self.assertEqual(version, "2.27.0-pre.10")


class ATagThatIsNotAReleaseIsNotOffered(unittest.TestCase):
    def test_a_tag_whose_release_is_still_building(self):
        """The tag is pushed before CI publishes; releases/tags answers 404."""
        github = FakeGitHub(
            listed=[PRE10],
            tags=["v2.27.0-pre.10", "v2.27.0-pre.11"],
            by_tag={"v2.27.0-pre.10": PRE10},
        )
        version, _ = github.check()
        self.assertEqual(version, "2.27.0-pre.10")

    def test_a_draft(self):
        github = FakeGitHub(
            listed=[PRE10],
            tags=["v2.27.0-pre.10", "v2.27.0-pre.11"],
            by_tag={"v2.27.0-pre.11": release("v2.27.0-pre.11", draft=True)},
        )
        version, _ = github.check()
        self.assertEqual(version, "2.27.0-pre.10")

    def test_a_release_without_this_platforms_binary(self):
        github = FakeGitHub(
            listed=[PRE10],
            tags=["v2.27.0-pre.10", "v2.27.0-pre.11"],
            by_tag={"v2.27.0-pre.11": release("v2.27.0-pre.11", asset=False)},
        )
        version, _ = github.check()
        self.assertEqual(version, "2.27.0-pre.10")


class TheListStandsWhenTheTagLookupFails(unittest.TestCase):
    def test_matching_refs_unavailable(self):
        class TagsDown(FakeGitHub):
            def get(self, url, **kwargs):
                response = super().get(url, **kwargs)
                if "matching-refs" in url:
                    response.status_code = 500
                return response

        github = TagsDown(listed=[PRE10], tags=["v2.27.0-pre.11"], by_tag={})
        version, url = github.check()
        self.assertEqual(version, "2.27.0-pre.10")
        self.assertEqual(url, "https://dl/v2.27.0-pre.10/ldm-linux")


if __name__ == "__main__":
    unittest.main()
