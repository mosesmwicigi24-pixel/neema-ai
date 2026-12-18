# Neema releases

## Develop and test

Create a branch or worktree for each feature. Use the local Docker Compose
development stack for the web and API with local database, Redis and test
credentials. Generate the iOS project with XcodeGen and use Xcode for a
simulator or your signed test device. Use Android Studio or Gradle to run the
Android app locally. Native builds can connect to the live API by default.
Use iOS fixture mode or an isolated test backend for tests that change data
or send messages.

Push a branch and open a PR to run checks. Merge ready changes into main.
Main runs checks and builds. It does not publish a production image or a
mobile GitHub Release.

## Release an exact revision

1. Review the main commit and the PRs that will ship together. Keep unfinished
   work on a feature branch. The main revision includes earlier merges.
2. In **Actions**, select **Build & Push** for web and API, **iOS** for an
   unsigned iPhone package, or **Android** for APKs. Select **Run workflow** on
   main and enter the full commit SHA in **release_sha**. A blank SHA in the
   mobile workflows runs builds only.
3. When GitHub opens the **neema-production** review, approve it only after
   checking that the run and the selected revision match the release you
   intended. The web and API preflight summary lists the commits since the
   previous approval. Mobile publish jobs wait for their applicable tests
   and package checks to pass.
4. For web and API, wait for the workflow to confirm the live health endpoint
   reports the requested commit. For mobile, verify the GitHub Release tag
   and its attached files. Installing an Xcode build on your own device uses
   the local testing workflow. iOS GitHub Releases contain unsigned packages
   for sideloading.

Web verification retries on up to three independent GitHub-hosted runners.
Each runner must confirm the exact API revision and the public sign-in page in
the same attempt; an unreachable runner alone does not establish a failed
deployment. The production release lock remains held until verification ends.
All unsuccessful, skipped, or missing results fail the final gate. The exact
cause of prior runner-specific network timeouts remains unverified: this is a
resilience measure, not a claim that the network issue is fixed. Re-running
only the failed gate cannot rerun previously completed probe jobs; investigate
connectivity and verify the current live revision separately. Do not re-run
the deploy job merely to retry verification, since it signs a new release.

## Server and GitHub configuration

The **neema-production** GitHub environment uses the owner's account as its
required reviewer, restricts releases to main, and disables administrator
bypass. Its signing key is an environment secret. The VPS verifies both
image digests and the commit in one signed record from the **neema-live**
branch. The branch contains the release record and its signature. Publishing
images or moving main cannot advance the record.

On the VPS, the root-owned verifier and wrapper are installed at
`/usr/local/libexec/neema-release/`. The public key is
`/etc/neema-release/public.pem`. During initial setup, compare the existing
containers, digests and health version with the signed baseline before
installing its `release.json` as `/var/lib/neema-release/active.json`. The
timer service points at the installed wrapper. Apply systemd unit changes
with daemon-reload, then verify a timer run reports the baseline as already
active without recreating either container.

For a new release, the verifier fetches the named commit's two Compose files
and uses the existing project name, named volumes and production environment
file. It pulls both pinned images before changing any container. It records
an attempted release before starting containers, then records it as active
only when the API reports the expected SHA and the web sign-in responds.

## Failed release or rollback

Check `systemctl status neema-deploy.service`, its journal and the live health
version. A failed image pull leaves the current containers running. If
containers began starting and the health check fails, the timer will not
reapply the same release. Check migration state and data compatibility before
authorizing any retry or rollback. The previous records and image digests are
in the **neema-live** history. An operator can use them to prepare a newly
approved, signed recovery record with an increased sequence after checking
schema compatibility. The verifier rejects old or forged records.
