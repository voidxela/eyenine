# Native Linux alpha publication

The read-only [Linux qualification workflow](workflows/linux-qualification.yml) is the single build and test path for both PRs and releases. A green PR or merge is not authorization to publish. Use the explicit request pattern proven in Housekeeparr.

1. Obtain separate approval for the exact alpha tag, source commit already on main, and release notes. The tag must match the project version followed by `-alpha.N`.
2. Create a short-lived branch `release-publish/vX.Y.Z-alpha.N` from the reviewed workflow revision. Commit just `.github/release-request.json` with the fields `tag` (matching the branch suffix), `commit` (full source SHA on main) and `notes` (approved notes and limitations). Ordinary PRs, main pushes, and tags do not publish.
3. The release workflow validates the request and calls the read-only qualification at the exact requested source revision. It runs the core and two visual passes, packages with PyInstaller, runs the actual packaged desktop smoke under Xvfb, and stages a checksummed Linux x86-64 archive containing the source commit.
4. Only the final isolated publication job has repository write permission. It verifies the archive and sidecar, creates a draft prerelease, downloads and byte-compares the uploaded assets, then publishes. Check that the public tag resolves to the approved commit, the release is marked prerelease, and both assets are present.

No personal token, browser session, repository secret, stable-release claim, or Windows/macOS qualification is required. Do not overwrite a tag or release; inspect a partial draft before retrying. Retain diagnostics for 14 days. Exclude local monitoring history and credentials from source and release archives.
