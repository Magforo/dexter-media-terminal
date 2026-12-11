# Third-party components

The Windows executable contains Python, Tcl/Tk and the dependencies listed in
`requirements.txt`. The package includes their license notices in its
`licenses` directory when extracted. PyInstaller bundles these components under
its bootloader license exception.

FFmpeg runs as a separate executable. The Windows package includes the GPL
version 3 or later build distributed in the
[`imageio-ffmpeg 0.6.0` Windows wheel](https://pypi.org/project/imageio-ffmpeg/0.6.0/#files).
The binary is the FFmpeg 7.1 essentials build from [Gyan's 7.1 release](https://github.com/GyanD/codexffmpeg/releases/tag/7.1).
See the [corresponding FFmpeg source revision](https://github.com/FFmpeg/FFmpeg/tree/b08d7969c550a804a59511c7b83f2dd8cc0499b8),
the [build's dependency list](https://www.gyan.dev/ffmpeg/builds/#libraries)
and the [GNU GPL version 3](https://www.gnu.org/licenses/gpl-3.0.html).

The project's own source code is covered by the [MIT license](LICENSE).
