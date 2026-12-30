import httpx
from typing import Optional


class GitHubService:
    """GitHub API client for repository operations."""

    def __init__(self, token: Optional[str] = None):
        self.token = token
        self.base_url = "https://api.github.com"
        self.headers = {
            **({"Authorization": f"Bearer {token}"} if token else {}),
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    async def get_repository(self, owner: str, repo: str) -> dict:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                f"{self.base_url}/repos/{owner}/{repo}", headers=self.headers
            )
            r.raise_for_status()
            return r.json()

    async def get_contents(self, owner: str, repo: str, path: str = "") -> list[dict]:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                f"{self.base_url}/repos/{owner}/{repo}/contents/{path}",
                headers=self.headers,
            )
            r.raise_for_status()
            return r.json()

    async def get_file_content(
        self, owner: str, repo: str, path: str, ref: str = "HEAD"
    ) -> str:
        import base64

        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                f"{self.base_url}/repos/{owner}/{repo}/contents/{path}",
                headers=self.headers,
                params={"ref": ref},
            )
            r.raise_for_status()
            data = r.json()
            if data.get("encoding") == "base64":
                return base64.b64decode(data["content"]).decode(
                    "utf-8", errors="replace"
                )
            return data.get("content", "")

    async def get_tree(self, owner: str, repo: str, sha: str = "HEAD") -> dict:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                f"{self.base_url}/repos/{owner}/{repo}/git/trees/{sha}?recursive=1",
                headers=self.headers,
            )
            r.raise_for_status()
            return r.json()

    async def create_branch(
        self, owner: str, repo: str, branch_name: str, from_sha: str
    ) -> dict:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(
                f"{self.base_url}/repos/{owner}/{repo}/git/refs",
                headers=self.headers,
                json={"ref": f"refs/heads/{branch_name}", "sha": from_sha},
            )
            r.raise_for_status()
            return r.json()

    async def create_pull_request(
        self,
        owner: str,
        repo: str,
        title: str,
        body: str,
        head: str,
        base: str = "main",
    ) -> dict:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(
                f"{self.base_url}/repos/{owner}/{repo}/pulls",
                headers=self.headers,
                json={
                    "title": title,
                    "body": body,
                    "head": head,
                    "base": base,
                    "draft": True,
                },
            )
            r.raise_for_status()
            return r.json()

    async def get_default_branch_sha(
        self, owner: str, repo: str, branch: str = "main"
    ) -> str:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                f"{self.base_url}/repos/{owner}/{repo}/git/ref/heads/{branch}",
                headers=self.headers,
            )
            r.raise_for_status()
            return r.json()["object"]["sha"]

    async def create_commit(self, owner, repo, sha, files):
        url = f"{self.base_url}/repos/{owner}/{repo}/git"
        async with httpx.AsyncClient(timeout=15, headers=self.headers) as client:
            base = (await client.get(f"{url}/commits/{sha}")).raise_for_status().json()
            tree = base["tree"]["sha"]
            listing = (
                (await client.get(f"{url}/trees/{tree}?recursive=1"))
                .raise_for_status()
                .json()
            )
            if listing.get("truncated"):
                raise ValueError("Incomplete tree")
            entries = {item["path"]: item for item in listing["tree"]}
            changes = []
            for file in files:
                path = file["path"]
                old = entries.get(path)
                if (old is None) != (file["action"] == "create") or (
                    old and old["mode"] != "100644"
                ):
                    raise ValueError("Unexpected base file or mode")
                parts = path.split("/")
                for n in range(1, len(parts)):
                    parent = entries.get("/".join(parts[:n]))
                    if parent and parent["type"] != "tree":
                        raise ValueError("Invalid parent")
                changes.append(
                    {
                        "path": path,
                        "mode": "100644",
                        "type": "blob",
                        "content": file["content"],
                    }
                )
            updated = (
                (
                    await client.post(
                        f"{url}/trees", json={"base_tree": tree, "tree": changes}
                    )
                )
                .raise_for_status()
                .json()
            )
            if updated["sha"] == tree:
                raise ValueError("No changes")
            commit = await client.post(
                f"{url}/commits",
                json={
                    "tree": updated["sha"],
                    "parents": [sha],
                    "message": "Apply reviewed CodePilot proposal",
                },
            )
            return commit.raise_for_status().json()["sha"]
