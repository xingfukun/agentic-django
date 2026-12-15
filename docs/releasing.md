# Releasing

This fork builds the `agentic-django` distribution. Install it from a
checkout, a pinned Git revision, or artifacts from this repository.
Build and smoke-test in the checkout before creating a preview tag.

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

## PyPI publishing

The [PyPI project](https://pypi.org/project/agentic-django/) belongs to the
upstream maintainers. The
[Trusted Publishing workflow](../.github/workflows/python-publish.yml) is
restricted to the upstream repository. This fork is distributed from Git
or a local build.

## Preview process

1. Pick a new PEP 440 alpha, beta or release-candidate tag such as `v0.6.0a1`.
   The version is derived from the Git tag by PDM.
2. After local verification, push the preview tag to the independent repository.
   The [draft release workflow](../.github/workflows/create-draft-release.yml)
   runs verification before creating the GitHub draft.
3. Review the draft alongside the [changelog](../CHANGELOG.md). Users can
   install the verified revision directly from Git.

The preview workflows accept alpha, beta and release-candidate distributions.
A stable release requires a separate decision and an updated release workflow.
