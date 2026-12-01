---
name: testcontainers-postgres
description: Run a project's PostgreSQL or pgvector integration tests against a disposable Docker database and report which tests actually ran.
metadata:
  dependencies: Docker, a compatible PostgreSQL image and the Python packages in requirements.txt
  upstream: https://github.com/testcontainers/testcontainers-python
---

# Exercise database-backed checks

Read the project's tests or contributor guide to find the expected connection variable, database version, extensions and test command. Use the project's existing disposable fixture when it supplies them. Otherwise the packaged `scripts/run_postgres.py` can start one database, wait for readiness, set the connection URL for the child command and remove the container on exit.

Run the helper from the captured Skill package in a Docker-enabled test environment. If the adapter provides resource text, save the pinned helper in authorized scratch space first. A Worker without Docker access can identify the checks and report the missing prerequisite. Use a project-compatible image with a version tag or digest. A suite that creates the `vector` extension needs a pgvector image for the chosen PostgreSQL major.

```sh
python "$skill_dir/scripts/run_postgres.py" --image "$test_image" --url-env "$test_url_variable" -- python -m pytest "$test_target" -q -rs
```

The child inherits its working directory. Run in the isolated test checkout and check that any other database settings used by the suite are scoped there. Record the image, command, exit status and skipped database cases. Keep the generated connection string out of reports.
