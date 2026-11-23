# Qt / PySide6 notice

This application uses unmodified PySide6-Essentials 6.10.2, Shiboken6 6.10.2 and
dynamically loaded Qt libraries from the corresponding official wheels.
Qt is copyright The Qt Company Ltd and other contributors.
The Qt libraries and bindings are separate from this application's code.

The package includes LGPLv3/GPL license texts and installed distribution notices.
For LGPL-covered components, users may replace the compatible dynamic libraries
in `_internal/PySide6` and `_internal/shiboken6` and debug such modifications.
The checksum checker reports modified files; it does not block execution.
Application source is supplied in `应用源码` to support inspection and rebuilding.
No statement here removes rights granted by a component's license.

Corresponding upstream sources and build information:

```text
https://download.qt.io/official_releases/qt/6.10/6.10.2/submodules/
https://code.qt.io/cgit/pyside/pyside-setup.git/tree/?h=v6.10.2
https://github.com/qt/qtbase/tree/v6.10.2
https://doc.qt.io/qtforpython-6/licenses.html
https://doc.qt.io/qt-6.10/licensing.html
```

License texts in this directory were retrieved from the Qt qtbase v6.10.2
`LICENSES` directory. Additional library copyrights and terms remain in the
package's respective third-party license directories.
