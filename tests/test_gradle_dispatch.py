from scripts.gradle import PROJECT, wrapper_command


def test_windows_uses_the_bat_wrapper() -> None:
    assert wrapper_command("win32") == [str(PROJECT / "gradlew.bat")]


def test_other_systems_use_the_shell_wrapper() -> None:
    assert wrapper_command("linux") == [str(PROJECT / "gradlew")]
    assert wrapper_command("darwin") == [str(PROJECT / "gradlew")]


def test_the_wrapper_files_exist() -> None:
    assert (PROJECT / "gradlew").exists()
    assert (PROJECT / "gradlew.bat").exists()
