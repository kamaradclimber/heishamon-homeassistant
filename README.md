# heishamon-homeassistant

An integration for heatpumps handled by [heishamon](https://github.com/heishamon/HeishaMon).

## Installation

Installation should be done using [hacs](https://hacs.xyz/).
1-click: [![Open in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=kamaradclimber&repository=heishamon-homeassistant&category=integration)

## Configuration

Just make sure you have an MQTT integration configured. Heishamon mqtt messages should quickly lead to auto-discovery. There is no way to configure one manually.

ℹ This integration supports any heishamon MQTT topic prefix (defaults to `panasonic_heat_pump`) and multiple heatpumps (experimental).

ℹ️ By default, all sensors related to less common setups (cooling, buffer, solar or pool) are disabled by default. They can easily enabled when looking at the "Aquarea HeatPump Indoor Unit" device under "entities not shown".

To recognize models recently added upstream, use **Refresh heat pump models** on the HeishaMon device in Home Assistant. Refreshing is manual, takes effect immediately, and is retained across Home Assistant restarts.

### HeishaMon 4.4 and topic groups

HeishaMon 4.4 introduced topic groups and turns the **Installer settings** group off by default. This affects both values that already existed and new installer readbacks such as static pressure, sensor offsets and efficiency stage times:

- `Aquarea Max pump duty configured`
- `Aquarea Buffer tank` / `Buffer_Installed`
- `Aquarea DHW Installed`
- `Aquarea Pump flowrate mode` / `Aquarea Pump Flowrate Mode`
- `Aquarea Liquid Type`
- `Aquarea use external outdoor sensor`
- `Aquarea anti freeze mode`
- `Aquarea Zone 1/2 sensor setting`
- `Aquarea Heating Control`
- `Aquarea Quiet Mode Priority`
- `Aquarea DHW Sensor Selection`

If you use any of these, enable **Settings → Topic groups → Installer settings** in HeishaMon after updating. While the group is off, those topics are not published and their Home Assistant entities stop updating. Values retained on the MQTT broker may remain visible until they are replaced or removed.

The new installer entities are disabled by default in Home Assistant as well. Enable the topic group first, then enable the entities you need. The new SG Ready entities are also disabled by default because they only apply to less common external-control setups.

### Recorder

HeishaMon publishes its values every few seconds, so some entities write many rows to the Home Assistant database while the heat pump runs. If you don't need the history of an entity, you can exclude it from the [recorder](https://www.home-assistant.io/integrations/recorder/), for example:

```yaml
recorder:
  exclude:
    entity_globs:
      - sensor.panasonic_heat_pump_stats*
    entities:
      - sensor.panasonic_heat_pump_main_high_pressure
      - sensor.panasonic_heat_pump_main_low_pressure
      - sensor.panasonic_heat_pump_main_fan1_motor_speed
      - sensor.panasonic_heat_pump_main_expansion_valve
```

The entity IDs assume the default MQTT topic prefix `panasonic_heat_pump`. Excluded entities keep their current state in Home Assistant, but they have no history and no long-term statistics.


## Alternatives

If you own Panasonic CZ-TAW1 module and have access to Panasonic smart cloud: use [https://github.com/cjaliaga/home-assistant-aquarea](https://github.com/wpatrik14/home-assistant-aquarea) or https://github.com/ronhks/panasonic-aquarea-smart-cloud-mqtt.

⚠️ this integration and home-assistant-aquarea use the same subdirectory in `custom_components` so they cannot be installed via hacs at the same time.
Uninstall one before installing the other.

Another alternative is https://github.com/IoTLabs-pl/PanaProxy, a more recent project.

## UI

When using compensation curves method, one can add a nice card to represent the values using [ploty](Plotly Graph Card)

```
type: vertical-stack
cards:
  - type: vertical-stack
    cards:
      - type: horizontal-stack
        cards:
          - type: entities
            entities:
            - entity: number.panasonic_heat_pump_main_z1_heat_curve_outside_low_temp
              name: "x_min: Outside temp lowest point"
            - entity: number.panasonic_heat_pump_main_z1_heat_curve_target_low_temp
              name: "y_min: Target temp lowest point"
      - type: horizontal-stack
        cards:
          - type: entities
            entities:
            - entity: number.panasonic_heat_pump_main_z1_heat_curve_outside_high_temp
              name: "x_max: Outside temp highest point"
            - entity: number.panasonic_heat_pump_main_z1_heat_curve_target_high_temp
              name: "y_max: Target temp highest point"
  - type: custom:plotly-graph
    refresh_interval: 10
    title: Heat curve
    defaults:
      entity:
        show_value: true
        line:
          shape: spline
    layout:
      xaxis:
        type: number
        autorange: true
    entities:
      - entity: ''
        name: Zone 2
        x:
          - >-
            $ex
            hass.states['number.panasonic_heat_pump_main_z2_heat_curve_outside_low_temp'].state
          - >-
            $ex
            hass.states['number.panasonic_heat_pump_main_z2_heat_curve_outside_high_temp'].state
        'y':
          - >-
            $ex
            hass.states['number.panasonic_heat_pump_main_z2_heat_curve_target_high_temp'].state
          - >-
            $ex
            hass.states['number.panasonic_heat_pump_main_z2_heat_curve_target_low_temp'].state
      - entity: ''
        name: Zone 1
        x:
          - >-
            $ex
            hass.states['number.panasonic_heat_pump_main_z1_heat_curve_outside_low_temp'].state
          - >-
            $ex
            hass.states['number.panasonic_heat_pump_main_z1_heat_curve_outside_high_temp'].state
        'y':
          - >-
            $ex
            hass.states['number.panasonic_heat_pump_main_z1_heat_curve_target_high_temp'].state
          - >-
            $ex
            hass.states['number.panasonic_heat_pump_main_z1_heat_curve_target_low_temp'].state
```

## Also look at

https://github.com/waermewacht/integration is a great integration to provide in depth details about heatpump behavior, some health checks and allows to analyse heatpump performance. It detects heatpump using heishamon natively.

https://github.com/Heronimonimo/HeishaOpt optimizes your heat pump: it plans when and how hard to heat, using the electricity price, the weather and a model of your house, and steers the heat pump through this integration.
