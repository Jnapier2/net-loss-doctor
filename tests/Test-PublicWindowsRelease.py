"""Build the public archive and exercise its Windows entry point."""

import argparse
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
VERSION = "2.17.1"
ARCHIVE_NAME = f"NetLossDoctor_{VERSION}_Public_Windows.zip"
ARCHIVE_ROOT = f"NetLossDoctor-{VERSION}-Public"
PUBLIC_FILES = (
    ".gitattributes",
    ".gitignore",
    "Compare-NetLossDoctorReports.ps1",
    "LICENSE.md",
    "NetLossDoctor.ps1",
    "PUBLIC_SOURCE_METADATA.json",
    "README.md",
    "SECURITY.md",
    "Start-NetLossDoctor.cmd",
    "examples/sample-diagnostic-summary.json",
    "tests/Test-LauncherContract.ps1",
    "tests/Test-SafetyContracts.ps1",
)


def build_archive(output):
    archive = output / ARCHIVE_NAME
    with zipfile.ZipFile(archive, "x") as package:
        for name in PUBLIC_FILES:
            # All allowlisted files are text. Keep the package independent of checkout settings.
            data = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            if name.endswith((".ps1", ".cmd")):
                data = data.replace(b"\n", b"\r\n")
            info = zipfile.ZipInfo(f"{ARCHIVE_ROOT}/{name}", (2026, 11, 28, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            package.writestr(info, data, compress_type=zipfile.ZIP_STORED)

    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    with archive.with_suffix(".zip.sha256").open("x", encoding="ascii", newline="\n") as sidecar:
        sidecar.write(f"{digest}  {archive.name}\n")
    return archive, digest


def run_windows_checks(archive, output):
    if os.name != "nt":
        raise RuntimeError("Public release checks require Windows.")
    system = Path(os.environ["SystemRoot"]) / "System32"
    native = system / "WindowsPowerShell/v1.0/powershell.exe"
    cmd = system / "cmd.exe"
    env = os.environ.copy()
    env.pop("NLD_HOME", None)
    with tempfile.TemporaryDirectory(prefix="NetLossDoctor release ", dir=output) as scratch:
        scratch = Path(scratch)
        caller = scratch / "Unrelated working directory"
        caller.mkdir()
        logs = scratch / "isolated-temp"
        logs.mkdir()
        env["TEMP"] = env["TMP"] = str(logs)
        project = scratch / ARCHIVE_ROOT
        with zipfile.ZipFile(archive) as package:
            expected = {f"{ARCHIVE_ROOT}/{name}" for name in PUBLIC_FILES}
            if set(package.namelist()) != expected or package.testzip() is not None:
                raise RuntimeError("Public archive integrity check failed.")
            for name in PUBLIC_FILES:
                path = project / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(package.read(f"{ARCHIVE_ROOT}/{name}"))

        def check(description, command, stdin=b"", status=0, required=()):
            result = subprocess.run(
                command, cwd=caller, env=env, input=stdin, capture_output=True,
                timeout=45, check=False,
            )
            observed = result.stdout + result.stderr
            if result.returncode != status or any(marker not in observed for marker in required):
                raise RuntimeError(
                    f"{description} failed (exit {result.returncode}, expected {status})."
                )
            print(f"PASS: {description}", flush=True)

        for test, marker in (
            ("Test-SafetyContracts.ps1", b"verified safety invariants"),
            ("Test-LauncherContract.ps1", b"canonical launcher is root-relative"),
        ):
            check(
                test,
                [str(native), "-NoLogo", "-NoProfile", "-NonInteractive", "-File",
                 str(project / "tests" / test)],
                required=(marker,),
            )

        launcher = project / "Start-NetLossDoctor.cmd"

        def launch(description, flags="", stdin=b"", status=0, required=()):
            suffix = f" {flags}" if flags else ""
            command = f'"{cmd}" /d /s /c ""{launcher}"{suffix}"'
            check(description, command, stdin, status, required)

        preview = b"No diagnostics were executed"
        launch("blank Enter selects the doctor preview", "-Menu -DryRun",
               b"\r\n", required=(b"Mode: doctor", preview))
        launch("invalid input can be corrected", "-Menu -DryRun",
               b"?\r\n\r\n", required=(b"Choose Enter, 1-4, H, or Q.", b"Mode: doctor"))
        launch("standard preview remains read-only", "-Menu", b"2\r\n",
               required=(b"Mode: standard", preview))
        launch("quick selection respects dry run", "-Menu -DryRun", b"3\r\n",
               required=(b"Mode: quick", preview))
        launch("menu exit", "-Menu", b"q\r\n", required=(b"public diagnostic menu",))
        launch("end of input exits", "-Menu", required=(b"public diagnostic menu",))
        launch("redirected active probes are refused", "-Menu", b"4\r\n", 2,
               required=(b"For unattended network probes",))
        launch("mixed menu and mode is rejected", "-Menu -Mode standard", status=2,
               required=(b"Use either -Menu or -Mode.",))
        launch("canonical launcher forwards explicit mode", "-Mode standard -DryRun",
               required=(b"Mode: standard", preview))

        reports = project / "exports/NetLossDoctor_Reports"
        if reports.exists() or (caller / "exports").exists():
            raise RuntimeError("A preview or canceled selection wrote a report.")
        diagnostic = (b"Running program self-diagnostic and compact export check",)
        launch("default local self-test", required=diagnostic)
        launch("blank Enter runs the native local self-test", "-Menu", b"\r\n",
               required=diagnostic)
        bundles = sorted(reports.rglob("*_SUPPORT_EXPORT.zip"))
        if len(bundles) != 2 or (caller / "exports").exists():
            raise RuntimeError("Unexpected report or support export location.")
        for bundle in bundles:
            with zipfile.ZipFile(bundle) as saved:
                records = [name for name in saved.namelist() if name.endswith("EXPORT_CONTENTS.txt")]
                if (
                    saved.testzip() is not None or len(saved.infolist()) > 20
                    or len(records) != 1
                    or b"Sensitivity: support-redacted" not in saved.read(records[0])
                ):
                    raise RuntimeError("The local support archive failed its integrity check.")
        print("PASS: both offline support archives retain their redaction label", flush=True)

        check(
            "comparison helper accepts reports from the current public edition",
            [str(native), "-NoLogo", "-NoProfile", "-NonInteractive", "-File",
             str(project / "Compare-NetLossDoctorReports.ps1"), "-Days", "1"],
        )
        if not tuple(reports.glob("NetLossDoctor_Comparison_*.txt")):
            raise RuntimeError("No local comparison report was produced.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--build-only", action="store_true")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    archive, digest = build_archive(output)
    print(f"PUBLIC_ARCHIVE_SHA256={digest}", flush=True)
    if not args.build_only:
        run_windows_checks(archive, output)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != digest:
            raise RuntimeError("The release archive changed during verification.")
        print(f"VERIFIED_ARCHIVE_SHA256={digest}", flush=True)


if __name__ == "__main__":
    main()
