# Installation and startup

## Software-only checks

Use a shell with Python 3.11 or newer and Node.js available.

```sh
./doram setup --install
./doram test
./doram start --native-only --no-browser --port 8765
```

Open `http://127.0.0.1:8765/rescue-os.html`. The start command runs in the foreground. Stop it with `./doram stop` from another terminal or interrupt the foreground process. The software checks and an idle server smoke test do not validate RF reception.

The launcher accepts `DORAM_PYTHON` for an explicit interpreter. With an existing Conda environment called `doram`, activate it before running the launcher so the radio driver bindings and Python environment stay together. The standard setup only installs the dependencies in `requirements.txt` if NumPy is missing. Analytical optional dependencies are listed under `requirements-*.txt`. The clean source release retains lock or requirement files where they exist.

## B200mini

Use UHD and Python bindings built for the same environment. Connect an electrically compatible antenna to RX2 and connect the receiver via USB. Configure the serial printed on your own B200mini locally. In the clean source release no device serial is preconfigured.

```sh
conda activate doram
export DORAM_B200MINI_SERIAL='<your-receiver-serial>'
./doram doctor --receiver b200mini
./doram start --receiver b200mini --no-browser
```

Select **Démarrer la recherche** in the browser. Closing the page does not itself stop an active backend mission. Use **Arrêter** first.

The project previously used UHD 4.11 on macOS ARM64. For UHD, GNU Radio, libiio and Swift prerequisites use the supported system tools and driver documentation for your host. The private evidence includes a Pluto observation path and independent GNU Radio checks. Hardware interoperability remains dependent on the actual device, USB transport and radio configuration.

macOS location and native Bluetooth permissions are requested and enforced by the operating system. Bluetooth laboratory discovery requires an explicit configured laboratory device and operator authorization. Its configuration is local. Keep private identifiers out of browser recordings, shell logs and repository files.
