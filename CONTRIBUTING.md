# Contributing

- Work on a focused branch and open a pull request against `main`; include the related issue and acceptance criteria.
- Follow red-green-refactor: add failing tests, implement the behavior, refactor once green. Preserve the architecture and keep package policy in one place.
- Run the commands in [README](README.md); all CI jobs must pass before merging. Aim for 80% or more line and branch coverage independently and CRAP no higher than 50 per function.
- Use synthetic fixtures, never proprietary software or game mod contents, credentials or personal paths. Treat uploads as untrusted and add regression tests for security fixes.
- Document changed external behavior and any new design decisions. No direct deployment from the Flask development server.
