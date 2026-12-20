# Support

Agent Video Studio is maintained on a best-effort, community basis for the
current `main` branch. There is no paid support, guaranteed response time or
supported release branch yet.

## Where to ask

- **Bug reports and focused feature proposals:** use this repository's
  GitHub Issues page.
- **Security vulnerabilities:** follow [SECURITY.md](SECURITY.md) and use
  GitHub private vulnerability reporting instead of a public issue.
- **Conduct concerns:** use GitHub's private abuse reporting controls and
  follow [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
- **Contribution planning:** read [CONTRIBUTING.md](CONTRIBUTING.md) and
  [docs/governance.md](docs/governance.md) before opening a pull request.

## What to include

Provide the repository revision, operating system, Python and FFmpeg/ffprobe
versions, the exact command or API call, a minimal synthetic input, expected
and actual results, and any relevant logs with personal paths, credentials,
media and tokens removed. Do not attach private footage, voice recordings,
music or unredacted captures.

Before reporting a rendering problem, check `python -B tools/harness_check.py --json`
and the relevant tests. If a command fails after writing partial output,
report the error and preserve the output name; do not overwrite existing
takes while investigating.

## Scope limits

Support covers reproducible framework behavior and documentation. It does
not include individualized creative direction, rights clearance for your
media, hosted accounts, remote infrastructure, cloud rendering or third-party
tools such as FFmpeg. Optional experimental workflows and local services are
supported only to the extent documented and tested in the current checkout.
