# Windows runtime prerequisites

The Windows archive requires supported Windows 10 or 11 x64 and the official
Microsoft Visual C++ v14 x64 Redistributable. Install the latest supported
x64 version from Microsoft's download page if it is not already present.
The build uses a VC runtime from toolset version 14.44.35211.0, so the
installed v14 redistributable must be at least that recent.

The archive does not include Microsoft runtime DLLs or the redistributable
installer. Windows supplies the Universal CRT and Windows API-set components.
The PyInstaller spec leaves those components and the VC runtime to the target
system. The builder checks the collected files for known prerequisite names
and Microsoft version metadata. It fails if it finds a remaining Microsoft
binary. Files without version metadata cannot be conclusively attributed by
this check.

Microsoft permits redistribution of its VC runtime packages and individual
binaries only under applicable Visual Studio license terms. This project
links to Microsoft's official download page for users to obtain the runtime
directly. Any future plan to redistribute the installer or DLLs requires a
separate license and provenance review. The project MIT license does not
grant Microsoft rights.

Microsoft guidance

- https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist
- https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files
- https://learn.microsoft.com/en-us/cpp/windows/universal-crt-deployment
