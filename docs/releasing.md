# Releasing

The repository is prepared for preview releases of `django-agent-runtime`.
Build and smoke-test in the checkout before creating a tag.

```bash
pdm run check
pdm build
python -m twine check --strict dist/*
python scripts/verify_distributions.py dist
```

The distribution verifier installs the wheel and sdist into separate fresh
virtual environments. It checks pip dependencies, Django imports, migration of
an empty SQLite database, URL loading and the included MIT license. The GitHub
gate also runs the project's full CI workflow. Use an output directory with
one wheel and one sdist when invoking the verifier.

## Trusted Publishing setup

The [publish workflow](../.github/workflows/python-publish.yml) uses GitHub
OIDC under the `release` environment. Configure that environment in GitHub with
maintainer approval for publishing. For the first upload, register a
[pending trusted publisher](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)
in PyPI with these values.

| Field | Value |
| --- | --- |
| PyPI project | `django-agent-runtime` |
| GitHub owner | `xingfukun` |
| Repository | `django-agent-runtime` |
| Workflow filename | `python-publish.yml` |
| GitHub environment | `release` |

The workflow verifies it is running in the intended repository. If the PyPI
project already exists, its owners must add the trusted publisher in the
[existing project settings](https://docs.pypi.org/trusted-publishers/adding-a-publisher/).

## Preview process

1. Pick a new PEP 440 alpha, beta or release-candidate tag such as `v0.6.0a1`.
   The version is derived from the Git tag by PDM.
2. After local verification, push the preview tag to the independent repository.
   The [draft release workflow](../.github/workflows/create-draft-release.yml)
   runs verification before creating the GitHub draft.
3. Review the draft alongside the [changelog](../CHANGELOG.md). When authorized,
   publish it as a GitHub prerelease. The upload workflow verifies the published
   revision and passes those exact build artifacts to the publishing job.
4. Approve the protected environment and confirm that both files appear on the
   PyPI project with the expected version and provenance.

The preview workflows accept alpha, beta and release-candidate distributions.
A stable release requires a separate decision and an updated release workflow.
