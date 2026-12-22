from importlib import metadata

from oh_my_minicode import __version__


def test_version():
    assert __version__
    assert __version__ != "0.0.0"


def test_installed_metadata_matches_source_version():
    assert metadata.version("oh-my-minicode") == __version__
