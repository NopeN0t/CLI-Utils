from enum import Enum

class ProgramPresets (Enum):
    Default = 1,
    Lossless = 2,
    Transcode = 3,
    Lowres = 4,
    @classmethod
    def Presets(cls) -> list[str] :
        return [x.name.lower() for x in cls]