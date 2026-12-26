"""Exercise the real authorization logic without accessing GitHub."""

from unittest.mock import patch

from sweep_home import consent


def comment(repo="example/rounding", number=345):
    return {
        "id": number,
        "issue_url": f"https://api.github.com/repos/{repo}/issues/12",
        "html_url": f"https://github.com/{repo}/issues/12#issuecomment-{number}",
        "user": {"id": 87, "type": "User"},
        "author_association": "MEMBER",
        "body": f"OSS Sweep consent v1 {repo} volunteer-proposals 2099-01-01T00:00:00Z",
    }


def authorize(test, queue, *extra):
    def github(path):
        owner, project = path.split("/")[2:4]
        return comment(f"{owner}/{project}")

    test.enterContext(patch.object(consent, "_read_github", side_effect=github))
    for repo in ("example/rounding", *extra):
        queue.authorize(repo, comment(repo)["html_url"])
