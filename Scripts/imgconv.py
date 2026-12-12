# Existing Libs
from argparse import ArgumentParser, ArgumentDefaultsHelpFormatter
from multiprocessing import cpu_count
from collections import namedtuple
from pathlib import Path
from typing import Any
import time
import sys

# Custom Libs
from Functions.helpers import Alert, ConvertTime, SizeToStr
from Libs.UserData import GetUserDataDir
from Libs.fftools import ImageAnalyzer
from Libs.imgconv import (
    Supports,
    exiftool_Check,
    Encoder_Presets,
    EncoderPreset,
    ProgramPresets,
)
from Colors.ConsoleColors import ConsoleColors as CC
from Functions.Image_Locator import LocateImages  # This does image checking too
from Functions.MetaDupe import MetaDupe_Image

# Frontend specfic for this program
from Frontend.imgconv import (
    RamModel,
    Dispatcher,
    TaskExecutionResult,
    RunMonitoredProcess,
)

# External Lib
from tqdm import tqdm

PROGRAM = "imgconv"
LOCAL_PATH = GetUserDataDir(PROGRAM)
FileResult = namedtuple("FileResult", "output before after")

SILENT = False


def log(msg: str, Color=CC.RESET, force: bool = False) -> None:
    if SILENT and not force:
        return
    print(f"{Color}[{PROGRAM}] {msg}{CC.RESET}")


def Get_Arguments() -> dict[str, Any]:
    parser = ArgumentParser(formatter_class=ArgumentDefaultsHelpFormatter)
    parser.add_argument("input_paths", nargs="+", type=str, help="File/Path to process")
    parser.add_argument(
        "-r", "--recursive", action="store_true", help="Enable Recursive Search"
    )
    parser.add_argument(
        "-f",
        "--format",
        required=True,
        choices=Supports.formats(),
        help="Supported Formats (Encoder must exists)",
    )
    parser.add_argument(
        "-p",
        "--preset",
        choices=ProgramPresets.Presets(),
        default=ProgramPresets.Default.name.lower(),
        help="Preset for encoder",
    )
    parser.add_argument(
        "-R",
        "--max_ram",
        type=int,
        metavar="MB",
        default=None,
        help="Max RAM allowed to use in MB (Default to 75 percent of avalible RAM)",
    )
    parser.add_argument("-k", "--keep", action="store_true", help="Keep original files")
    parser.add_argument(
        "-is",
        "--ignore_size",
        action="store_true",
        help="Keep converted results if output is bigger",
    )
    parser.add_argument(
        "-t",
        "--threads",
        type=int,
        metavar="THREADS",
        default=max(1, cpu_count() - 2),  # Left threads unused to prevent global OS lag
        help="Maximum number of parallelism, Default = Max threads - 2",
    )
    parser.add_argument(
        "-s",
        "--silent",
        action="store_true",
        help="Suppress console output (errors still shown)",
    )
    return vars(parser.parse_args())


def process_file(
    task: tuple[Path, EncoderPreset, str, bool, bool],
) -> TaskExecutionResult:
    path, preset, fmt, keep, ignore_size = task
    before = path.stat().st_size
    after = -1
    output = path.with_suffix(f".{fmt}")
    max_ram = 0

    try:
        log(f"  Processing {path}")

        result, max_ram = RunMonitoredProcess(preset.command(path, output))
        if result.returncode != 0:
            raise RuntimeError(
                f"{preset.encoder} exited with code {result.returncode}\n"
                f"{result.stderr.strip()}"
            )

        if MetaDupe_Image(path, output).exitcode != 0:
            log(f"Failed to duplicate metadata of {path}", CC.BLUE, force=True)

        after = output.stat().st_size

        # Prevent larger output
        if after > before:
            log("Output is larger than original file", CC.INFO)
            if not ignore_size:
                output.unlink()  # This make output nolonger exists
                after = -1  # Don't count deleted output as a success

        if not keep and output.exists():
            path.unlink()

    except Exception as e:
        log(f"Failed processing {path} {e}", CC.RED, force=True)

    return TaskExecutionResult(FileResult(output, before, after), max_ram)


def Main():
    global SILENT
    args = Get_Arguments()
    SILENT = args["silent"]

    if not Supports.check_format(args["format"]) or not exiftool_Check(False):
        raise FileNotFoundError(f"{CC.FATAL}Tool not found")

    preset_str = args["preset"]

    # Setup Process
    PRESET = Encoder_Presets.get_preset(args["format"], preset_str)
    PATHS = LocateImages(args["input_paths"], args["recursive"])
    BAS_SIZE = 0
    RES_SIZE = 0
    PROCESESD = 0

    # Setup Task Dispatcher and RAM model
    MODEL_PATH = LOCAL_PATH / f"{args["format"]}_{preset_str}.json"
    MODEL = RamModel()
    if MODEL_PATH.exists():
        MODEL.load(MODEL_PATH)
    DP = Dispatcher(MODEL, ram_budget_mb=args["max_ram"], max_workers=args["threads"])

    log(f"Images found : {len(PATHS)}", CC.INFO)
    log(f"Converting to {args["format"]} using {preset_str} preset", CC.INFO)

    # Generating Tasks
    for path in tqdm(PATHS, desc="Generating Tasks", total=len(PATHS), disable=args["silent"]):
        DP.add_task(
            process_file,
            [(path, PRESET, args["format"], args["keep"], args["ignore_size"])],
            megapixels=ImageAnalyzer(path).megapixel,
            name=path.name,
        )

    log(f"n>> {PRESET.encoder} {" ".join(PRESET.params)}", CC.RED)

    # Executing Tasks
    for _ in DP.run():
        if _.result.after != -1:
            BAS_SIZE += _.result.before
            RES_SIZE += _.result.after
            PROCESESD += 1

    # Save model for future use
    MODEL.save(MODEL_PATH)

    log(f"Processed {PROCESESD}/{len(PATHS)} images", CC.YELLOW)
    if BAS_SIZE > 0:
        log(
            f"Space Saved : {SizeToStr(RES_SIZE)}/{SizeToStr(BAS_SIZE)} ({SizeToStr(BAS_SIZE - RES_SIZE)} : {round((RES_SIZE / BAS_SIZE)*100, 4)}%)",
            CC.YELLOW,
        )
    else:
        log("Space Saved : n/a (no image was successfully processed)", CC.YELLOW)


if __name__ == "__main__":
    try:
        START = time.perf_counter()
        Main()
        sys.exit(0)
    except KeyboardInterrupt:
        sys.exit(-1)
    except Exception as e:
        log(f"An error has occored\n{e}", force=True)
        sys.exit(-1)
    finally:
        log(
            f"Time Taken (Menuing Counts) Time taken {ConvertTime(START, time.perf_counter())}",
            CC.YELLOW,
        )
        Alert()
