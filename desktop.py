"""Entry point for the standalone Windows application and its download workers."""

import sys


def run_worker(script, args):
    # A windowed executable starts with no Python streams. The GUI redirects
    # the worker's Windows stdout and stderr handles into a progress pipe.
    import ctypes
    import msvcrt
    import os

    kernel = ctypes.windll.kernel32
    get_handle = kernel.GetStdHandle
    get_handle.argtypes = (ctypes.c_uint32,)
    get_handle.restype = ctypes.c_void_p
    for name, number in (("stdout", -11), ("stderr", -12)):
        stream = getattr(sys, name)
        if stream is None:
            handle = get_handle(number)
            if handle in (None, ctypes.c_void_p(-1).value):
                stream = open(os.devnull, "w", encoding="utf-8")
            else:
                fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
                stream = open(fd, "w", encoding="utf-8", errors="replace", buffering=1, closefd=False)
            setattr(sys, name, stream)
        else:
            stream.reconfigure(encoding="utf-8", errors="replace")

    if script == "download_video.py":
        from download_video import main
    elif script == "download_audio.py":
        from download_audio import main
    else:
        raise ValueError("Unknown download worker.")
    return main(args)


def main():
    args = sys.argv[1:]
    if len(args) >= 2 and args[0] == "--worker":
        return run_worker(args[1], args[2:])
    if args == ["--audio"]:
        from audio_app import main as show
    elif args == ["--sync"]:
        from sync_audio import main as show
    else:
        from app import main as show
    show()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
