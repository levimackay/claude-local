# ServerToggle

A menu bar dot that turns the model server on the Windows gaming PC on and off. Filled dot is on, dashed is starting, empty is off, and an exclamation mark means the PC can't be reached. It talks to the PC with `ssh gamingpc` and `C:\llama\server-ctl.ps1`, so SSH key login to that host must already work.

Build (makes `build/ServerToggle.app`):

    bash mac/ServerToggle/build.sh

Check the connection without opening the app:

    mac/ServerToggle/build/ServerToggle.app/Contents/MacOS/ServerToggle --check

Install (copies to `~/Applications` and starts at login):

    bash mac/ServerToggle/install.sh

Uninstall:

    bash mac/ServerToggle/install.sh --uninstall
