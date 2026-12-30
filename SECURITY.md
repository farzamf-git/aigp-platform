# Security policy

## Report a vulnerability

Do not open a public issue for a security problem. Use GitHub private
vulnerability reporting: open the repository's **Security** tab and select
**Report a vulnerability**. Include the affected path or package, the steps to
reproduce, and the impact you expect.

## Scope

This repository is a reference implementation and demo. The demo profile relaxes
some controls on purpose; [docs/production-hardening.md](docs/production-hardening.md)
lists them. A finding that only restates a listed demo relaxation is not a
vulnerability, but a way around a control that is on in both profiles is.

## Supported versions

Only the latest release on `main` receives fixes.
