from dataclasses import dataclass
from enum import Enum
import subprocess
import shutil

_ERROR = "\033[0m[\033[38;5;196mERROR\033[0m]"

def __ProgramExists(process : str, params : list) -> bool :
    '''
        Check if a program exists in PC
        
        :param process: Process name
        :type process: str
        :param params: Param to test if it exists ([program] --version)
        :type params: list
    '''
    if shutil.which(process) is None :
        return False
    try :
        subprocess.run(
            params,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
    except :
        return False

    return True

def _Custom_Checker(process : str, params : list, terminate : bool = True, NotFoundmsg : str = "") -> bool :
    '''
    Custom Checker with open control
    
    :param process: program name
    :type process: str
    :param params: parameters to given process
    :type params: str
    :param terminate: Exit program if failed
    :type terminate: bool
    :param NotFoundmsg: Message to show when failed to find the process
    :type NotFoundmsg: str
    :return: Check result (True if success otherwise False)
    :rtype: bool
    '''

    if not __ProgramExists(process, params) :
        print(NotFoundmsg)
        if terminate :
            sys.exit(1)
        return False
    return True
def exiftool_Check(terminate : bool = True) -> bool :
    '''Check if exiftool exists in user's PC'''

    if not __ProgramExists("exiftool", ["exiftool", "-ver"]) :
        print("\033[31m[Error] exiftool.exe not found\033[0m")
        if terminate :
            sys.exit(1)
        return False
    return True

@dataclass(frozen=True)
class Support:
    program: str
    command: tuple[str, ...]
    exit_on_failure: bool
    message: str

    def check(self):
        return _Custom_Checker(
            self.program,
            list(self.command),
            self.exit_on_failure,
            self.message,
        )


class Supports(Enum):
    JXL = Support(
        "cjxl",
        ("cjxl", "-V"),
        False,
        f"{_ERROR} cjxl.exe not found",
    )

    WEBP = Support(
        "cwebp",
        ("cwebp", "-version"),
        False,
        f"{_ERROR}cwebp.exe not found",
    )

    def check(self):
        return self.value.check()

    @classmethod
    def formats(cls) -> list[str]:
        return [support.name.lower() for support in cls]

    @classmethod
    def check_format(cls, format: str) -> bool:
        try:
            return cls[format.upper()].check()
        except KeyError:
            return False