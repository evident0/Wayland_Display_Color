import Clutter from 'gi://Clutter';
import Cogl from 'gi://Cogl';
import Gio from 'gi://Gio';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const BUS_NAME = 'com.linuxrgbmonitor.Saturation';
const OBJECT_PATH = '/com/linuxrgbmonitor/Saturation';
const INTERFACE = `
<node>
  <interface name="com.linuxrgbmonitor.Saturation">
    <method name="SetSaturation">
      <arg type="s" direction="in" name="connector"/>
      <arg type="d" direction="in" name="factor"/>
    </method>
    <method name="GetSaturation">
      <arg type="s" direction="in" name="connector"/>
      <arg type="d" direction="out" name="factor"/>
    </method>
  </interface>
</node>`;

const MAX_MONITORS = 8;
const SLOTS = [...Array(MAX_MONITORS).keys()];

// rectN is x, y, right, bottom as a fraction of the stage. The mix happens in
// linear light with BT.709 luminance weights, matching the KDE backend.
const DECLARATIONS = `
${SLOTS.map(i => `uniform vec4 rect${i};\nuniform float factor${i};`).join('\n')}

float saturation_at(vec2 pos) {
${SLOTS.map(i => `  if (all(greaterThanEqual(pos, rect${i}.xy)) && all(lessThan(pos, rect${i}.zw))) return factor${i};`).join('\n')}
  return 1.0;
}
`;
const SOURCE = `
float saturation = saturation_at(cogl_tex_coord_in[0].xy);
if (saturation != 1.0) {
  vec3 linear_rgb = pow(max(cogl_color_out.rgb, 0.0), vec3(2.2));
  float luminance = dot(linear_rgb, vec3(0.2126390, 0.7151687, 0.0721923));
  vec3 mixed = mix(vec3(luminance), linear_rgb, saturation);
  cogl_color_out.rgb = pow(clamp(mixed, 0.0, 1.0), vec3(1.0 / 2.2));
}
`;

// Kept at module level so the values survive the disable/enable cycle that
// GNOME Shell does around the lock screen.
const factors = new Map();

export default class DisplayColorSaturation extends Extension {
    enable() {
        this._effect = null;
        this._monitorsChangedId = Main.layoutManager.connect('monitors-changed', () => this._sync());
        this._dbus = Gio.DBusExportedObject.wrapJSObject(INTERFACE, this);
        this._dbus.export(Gio.DBus.session, OBJECT_PATH);
        this._nameId = Gio.DBus.session.own_name(BUS_NAME, Gio.BusNameOwnerFlags.NONE, null, null);
        this._sync();
    }

    disable() {
        Gio.DBus.session.unown_name(this._nameId);
        this._dbus.unexport();
        this._dbus = null;
        Main.layoutManager.disconnect(this._monitorsChangedId);
        this._removeEffect();
    }

    SetSaturation(connector, factor) {
        if (!Number.isFinite(factor))
            throw new Error('Saturation factor must be a finite number');
        if (this._monitorFor(connector) === null)
            throw new Error(`Unknown monitor: ${connector}`);
        factors.set(connector, Math.min(2, Math.max(0, factor)));
        this._sync();
    }

    GetSaturation(connector) {
        return factors.get(connector) ?? 1;
    }

    _monitorFor(connector) {
        const index = global.backend.get_monitor_manager().get_monitor_for_connector(connector);
        return Main.layoutManager.monitors[index] ?? null;
    }

    _sync() {
        const active = [];
        for (const [connector, factor] of factors) {
            const monitor = this._monitorFor(connector);
            if (monitor && Math.abs(factor - 1) >= 0.0005)
                active.push([monitor, factor]);
        }

        if (active.length === 0) {
            this._removeEffect();
            return;
        }

        if (!this._effect) {
            const snippet = Cogl.Snippet.new(Cogl.SnippetHook.FRAGMENT, DECLARATIONS, SOURCE);
            this._effect = Clutter.ShaderEffect.new_with_snippet(snippet);
            Main.layoutManager.uiGroup.add_effect(this._effect);
            // Fullscreen windows would otherwise bypass the compositor.
            global.compositor.disable_unredirect();
        }

        const {width, height} = global.stage;
        for (const i of SLOTS) {
            const [monitor, factor] = active[i] ?? [null, 1];
            const rect = monitor
                ? [
                    monitor.x / width,
                    monitor.y / height,
                    (monitor.x + monitor.width) / width,
                    (monitor.y + monitor.height) / height,
                ]
                : [0, 0, 0, 0];
            this._effect.set_uniform_float(`rect${i}`, 4, rect);
            this._effect.set_uniform_float(`factor${i}`, 1, [factor]);
        }
        this._effect.queue_repaint();
    }

    _removeEffect() {
        if (!this._effect)
            return;
        Main.layoutManager.uiGroup.remove_effect(this._effect);
        this._effect = null;
        global.compositor.enable_unredirect();
    }
}
