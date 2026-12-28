# Releasing

HACS offers the published GitHub releases. The version comes from the tag and has to
match `manifest.json`.

## Once, in the settings of the repository

- Description, topics (for example `home-assistant`, `hacs`, `unifi`) and issues. HACS
  requires all three.
- The repository has to be public.

## Each release

1. Set `version` in `custom_components/unifi_port_profile/manifest.json`.
2. In `CHANGELOG.md`, rename `[Unreleased]` to `[x.y.z] - YYYY-MM-DD` and add a new
   empty `[Unreleased]` section above.
3. Check both: `python scripts/release_notes.py vx.y.z`
4. Merge into `main` and wait until CI and Validate have passed.
5. Create and push the tag `vx.y.z` on `main`.
6. The workflow runs all checks again and creates a **draft**. Review and publish it.
   Until then nobody is offered the version.

Versions with a suffix, such as `0.2.0-beta.1`, become pre-releases. HACS only offers
them to users who ask for them.

A published version is never replaced. Fix problems with a new one.
