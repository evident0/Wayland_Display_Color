# Display Color

A small app for adjusting your monitor colors on **Wayland**. Change red, green, blue, contrast, gamma and saturation separately for each monitor, on GNOME and KDE Plasma.

![Display Color window](screenshot.png)

It is meant for quickly improving poor laptop panels, similar to the Intel and AMD color controls on Windows. It does not replace full color calibration.

## Install

1. Install the system packages:

   - Debian/Ubuntu: `sudo apt install git python3 python3-pip python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gcc pkg-config python3-dev libwayland-dev wayland-protocols`
   - Fedora: `sudo dnf install git python3 python3-pip python3-gobject gtk4 libadwaita gcc pkgconf-pkg-config python3-devel wayland-devel wayland-protocols-devel`
   - Arch: `sudo pacman -S git python python-pip python-gobject gtk4 libadwaita gcc pkgconf wayland wayland-protocols`

   KDE also needs `kscreen-doctor`, which Plasma normally includes.

2. Install the app:

   ```bash
   git clone https://github.com/evident0/Wayland_Display_Color.git
   cd Wayland_Display_Color
   python3 -m pip install --user -e .
   ```

3. Run it:

   ```bash
   linux-rgb-monitor
   ```

Requires Python 3.10+ and libadwaita 1.5+.

## Saturation

- **KDE:** needs Plasma 6.6 or newer.
- **GNOME:** needs GNOME 51 and a small extension. Click **Install** below the Saturation slider, then log out and back in. Fullscreen games may run slightly slower while saturation is changed.

## Good to know

- GNOME forgets color adjustments when you log out. Turn on **Apply at Login** to restore them automatically.
- On KDE, turn off HDR and wide color gamut for the monitor you want to adjust.
- `linux-rgb-monitor --apply` applies your saved settings without opening the window.
- If the sliders are greyed out, turn on **Color Adjustments** and check the messages in the window.
