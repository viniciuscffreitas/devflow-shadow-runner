"""Smoke tests — validam que os pacotes são descobríveis como módulos Python."""


def test_tests_package_is_importable() -> None:
    import tests

    assert tests is not None


def test_devflow_sandbox_package_is_importable() -> None:
    import devflow_sandbox

    assert devflow_sandbox is not None


def test_devflow_sandbox_exposes_version() -> None:
    import devflow_sandbox

    assert hasattr(devflow_sandbox, "__version__")
    assert isinstance(devflow_sandbox.__version__, str)
    assert len(devflow_sandbox.__version__) > 0
