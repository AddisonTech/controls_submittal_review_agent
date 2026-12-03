"""System templates for the public benchmark (benchmarks/public).

Six system types that test set v2 does not cover: cooling-only VAV terminal unit,
parallel fan-powered terminal unit, series fan-powered terminal unit, dual-duct VAV
terminal unit, dedicated outdoor air system with energy recovery, and condenser water
system with cooling towers. Each template gives one system as:

  - the governing specification (sequence sections and points schedule) and the
    contractor's paraphrased sequence, in the v2 data classes from v2_templates.py,
    with the slots where an error can be planted;
  - the v1 sequence lines (SEQ: ...) that name the same tags, one network point that
    is read over the BAS network (a look-alike: it has no hardwired point), one
    sequence step that names a point found nowhere else (used only when that error
    is planted), and an alias pair for the legend.

Every sentence, value and tag here was written for this project. The sequence logic
is ordinary practice of the kind ASHRAE Guideline 36 describes for these systems, and
the points schedule columns follow UFGS 23 09 00; no text is copied from either. No
real site, client, company or person is named. Tags use generic system prefixes.
"""

from __future__ import annotations

from dataclasses import dataclass

from v2_templates import ABSENT, Alarm, Device, Para, Point, Section, System


@dataclass
class V1Info:
    seq: list            # v1 sequence lines, each starting "SEQ: "
    network: str         # sequence line that reads a network point (no SCOPE line: an unresolved look-alike)
    ghost_line: str      # sequence line naming a point that is on no drawing and in no points list
    ghost_tag: str
    alias: tuple         # (alias tag used on the points list, canonical tag on the drawings)


DEVICE_NAMES = {"TS": "Zone temperature sensor", "TT": "Temperature sensor", "FS": "Airflow sensor",
                "DA": "Damper actuator", "OS": "Occupancy sensor", "CO2": "Carbon dioxide sensor",
                "VLV": "Control valve actuator", "M": "Fan motor", "CS": "Current switch", "VFD": "Variable frequency drive",
                "SD": "Duct smoke detector", "FZ": "Low limit thermostat", "ES": "End switch", "WM": "Wheel motor",
                "VS": "Vibration switch", "LS": "Level switch", "HTR": "Basin heater contactor", "P": "Pump motor"}


def _system(key: str, eq: str, title: str, sheet: str, sections: list, points: list, extras: dict, local: list) -> System:
    by_dev: dict[str, Device] = {}
    for pt in points:
        d = by_dev.get(pt.device)
        if d is None:
            prefix = pt.device.split("-")[0]
            d = by_dev[pt.device] = Device(pt.device, f"{DEVICE_NAMES.get(prefix, 'Device')}, {pt.desc.lower()}",
                                           pt.ddc, sheet, [])
        d.points.append(pt.name)
    return System(key, eq, title, sections, points, list(by_dev.values()), extras, local)


def _x(text: str, eq: str) -> str:
    return text.replace("@", eq)


# ---------------------------------------------------------------------------
# 1. Cooling-only VAV terminal unit
# ---------------------------------------------------------------------------
def vav_cooling(n: int, v: int) -> tuple[System, dict, V1Info]:
    eq = f"VAV-{n}"
    p = dict(occ_h=(70, 69)[v % 2], occ_c=(75, 76)[v % 2], unocc_h=60, unocc_c=85, stby=2,
             vmin=(150, 200)[v % 2], vmax=(900, 1200)[v % 2], co2=(1000, 1100)[v % 2])
    S = [
        Section("3.1", "Zone Temperature", [
            Para("3.1.1", "Occupied zone setpoints shall be {T:occ_h} heating and {T:occ_c} cooling; unoccupied setpoints shall be {T:unocc_h} heating and {T:unocc_c} cooling.",
                 "Occupied setpoints are {T:occ_h} heating and {T:occ_c} cooling. Unoccupied setpoints are {T:unocc_h} heating and {T:unocc_c} cooling."),
            Para("3.1.2", _x("The zone temperature shall be the average of the three zone temperature sensors @-ZT1, @-ZT2 and @-ZT3.", eq),
                 _x("Zone temperature is the average of the three zone sensors @-ZT1, @-ZT2 and @-ZT3.", eq),
                 {"contra": _x("Zone temperature is the average of the two zone sensors @-ZT1 and @-ZT2.", eq)}),
        ]),
        Section("3.2", "Airflow Control", [
            Para("3.2.1", "The damper shall modulate to hold the airflow setpoint, which shall range from a minimum of {F:vmin} to a maximum of {F:vmax}.",
                 "The damper modulates to hold the airflow setpoint between {F:vmin} minimum and {F:vmax} maximum."),
            Para("3.2.2", "As the cooling loop rises from 0 to 100 percent, the airflow setpoint shall rise from the minimum to the maximum.",
                 "The airflow setpoint goes from minimum to maximum as the cooling loop goes from 0 to 100 percent."),
            Para("3.2.3", "The damper shall hold its minimum position until the air handler supply fan is proven on.",
                 "The damper stays at minimum until the air handler proves its supply fan on.",
                 {"interlock": ABSENT if v % 2 == 0 else "The damper stays at minimum for the first five minutes of the Occupied mode."}),
        ]),
        Section("3.3", "Occupancy and Ventilation", [
            Para("3.3.1", "When the occupancy sensor shows the zone vacant for 15 minutes in the Occupied mode, the zone shall go to Occupied Standby and both setpoints shall move out by {dT:stby}.",
                 "After 15 minutes with no occupancy in the Occupied mode, the zone goes to Occupied Standby and each setpoint moves out by {dT:stby}."),
            Para("3.3.2", "If the zone carbon dioxide level rises above {co2} ppm, the minimum airflow setpoint shall rise toward the maximum until the level falls.",
                 "Above {co2} ppm of carbon dioxide, the minimum airflow setpoint is raised toward the maximum until the level drops."),
        ]),
        Section("3.4", "Alarms", [
            Para("3.4.1", "If the airflow stays below 70 percent of setpoint for 5 minutes while the air handler runs, a Level 3 low airflow alarm shall be set.",
                 "A Level 3 low airflow alarm is set when airflow is under 70 percent of setpoint for 5 minutes with the air handler running."),
        ]),
    ]
    d = f"DDC-VAV{n}"
    P = [
        Point(f"{eq}-ZT1", "Zone temperature 1", "AI", "temp", (40, 100), f"TS-{n}-Z1", d),
        Point(f"{eq}-ZT2", "Zone temperature 2", "AI", "temp", (40, 100), f"TS-{n}-Z2", d),
        Point(f"{eq}-ZT3", "Zone temperature 3", "AI", "temp", (40, 100), f"TS-{n}-Z3", d),
        Point(f"{eq}-DAT", "Discharge air temperature", "AI", "temp", (30, 130), f"TT-{n}-DA", d),
        Point(f"{eq}-FLOW", "Primary airflow", "AI", "flow", (0, 2000), f"FS-{n}-AF", d, Alarm(3, "belowpct", 70, 5)),
        Point(f"{eq}-DMP", "Damper command", "AO", "pct", (0, 100), f"DA-{n}-VAV", d, bad_io="BO"),
        Point(f"{eq}-OCC", "Occupancy sensor", "BI", "bin", ("Vacant", "Occupied"), f"OS-{n}-Z", d),
        Point(f"{eq}-CO2", "Zone carbon dioxide", "AI", "ppm", (0, 2000), f"CO2-{n}-Z", d),
    ]
    extras = {"3.2.2": ("3.2.2a", "The airflow setpoint changes at no more than 10 percent of the maximum per minute.")}
    local = [Device(f"BD-{n}-INL", "Inlet balancing damper, manual", "-", "M-301", [], "none (manual damper, no BAS connection)")]
    v1 = V1Info(
        seq=[_x(f"SEQ: {d} averages @-ZT1, @-ZT2 and @-ZT3 for zone temperature control", eq),
             _x(f"SEQ: {d} modulates @-DMP to hold @-FLOW at the airflow setpoint", eq),
             _x(f"SEQ: {d} monitors @-DAT and reports it to the BAS", eq),
             _x(f"SEQ: {d} uses @-OCC for occupied standby and @-CO2 to raise the minimum airflow", eq)],
        network=f"SEQ: {d} reads AHU-{n}-SF-STS from the BAS network before releasing the damper",
        ghost_line=_x(f"SEQ: {d} opens @-RHV when the zone is below the heating setpoint", eq), ghost_tag=f"{eq}-RHV",
        alias=(f"{eq}-DA-TEMP", f"{eq}-DAT"))
    return _system("vav_cool", eq, f"Cooling-Only VAV Terminal Unit {eq}", "M-301", S, P, extras, local), p, v1


# ---------------------------------------------------------------------------
# 2. Parallel fan-powered terminal unit
# ---------------------------------------------------------------------------
def parallel_fpb(n: int, v: int) -> tuple[System, dict, V1Info]:
    eq = f"PFP-{n}"
    p = dict(occ_h=(70, 71)[v % 2], occ_c=(75, 74)[v % 2], unocc_h=60, unocc_c=85, vmin=(200, 250)[v % 2],
             vmax=(1000, 1400)[v % 2], fan_on=(5, 10)[v % 2], dat_max=(90, 95)[v % 2])
    S = [
        Section("3.1", "Zone Temperature", [
            Para("3.1.1", "Occupied zone setpoints shall be {T:occ_h} heating and {T:occ_c} cooling; unoccupied setpoints shall be {T:unocc_h} heating and {T:unocc_c} cooling.",
                 "Occupied setpoints are {T:occ_h} heating and {T:occ_c} cooling; unoccupied setpoints are {T:unocc_h} heating and {T:unocc_c} cooling."),
        ]),
        Section("3.2", "Primary Airflow", [
            Para("3.2.1", "The primary air damper shall modulate to hold the airflow setpoint between {F:vmin} and {F:vmax}, rising with the cooling loop.",
                 "The primary damper holds an airflow setpoint that rises with the cooling loop from {F:vmin} to {F:vmax}."),
            Para("3.2.2", "In heating, the primary airflow setpoint shall stay at the minimum.",
                 "During heating the primary airflow setpoint is held at minimum."),
        ]),
        Section("3.3", "Parallel Fan and Heating", [
            Para("3.3.1", "The parallel fan shall start when the heating loop rises above {fan_on} percent and stop when the heating loop falls to 0 percent.",
                 "The parallel fan starts above {fan_on} percent heating loop and stops when the heating loop reaches 0 percent."),
            Para("3.3.2", "The heating valve shall not open unless the parallel fan is proven on.",
                 "The heating valve is held closed until the parallel fan is proven on.",
                 {"interlock": "The heating valve opens on heating demand, and the parallel fan normally runs whenever the valve is open." if v % 2 == 0 else ABSENT}),
            Para("3.3.3", "In heating, the discharge air temperature shall be limited to {T:dat_max}.",
                 "Discharge air temperature is limited to {T:dat_max} while heating."),
        ]),
        Section("3.4", "Alarms", [
            Para("3.4.1", "If the fan status does not match its command for 15 seconds, a Level 2 fan failure alarm shall be set and the heating valve shall close.",
                 "A fan status that differs from its command for 15 seconds sets a Level 2 fan failure alarm and closes the heating valve."),
        ]),
    ]
    d = f"DDC-PFP{n}"
    P = [
        Point(f"{eq}-ZT", "Zone temperature", "AI", "temp", (40, 100), f"TS-{n}-Z", d),
        Point(f"{eq}-DAT", "Discharge air temperature", "AI", "temp", (30, 130), f"TT-{n}-DA", d),
        Point(f"{eq}-FLOW", "Primary airflow", "AI", "flow", (0, 2000), f"FS-{n}-AF", d),
        Point(f"{eq}-DMP", "Primary damper command", "AO", "pct", (0, 100), f"DA-{n}-PA", d, bad_io="BO"),
        Point(f"{eq}-FAN-C", "Parallel fan start/stop", "BO", "bin", ("Off", "On"), f"M-{n}-FAN", d),
        Point(f"{eq}-FAN-S", "Parallel fan status", "BI", "bin", ("Off", "On"), f"CS-{n}-FAN", d, Alarm(2, "mismatch", delay=15), bad_io="AI"),
        Point(f"{eq}-HWV", "Heating valve command", "AO", "pct", (0, 100), f"VLV-{n}-HW", d, bad_io="BO"),
    ]
    extras = {"3.3.1": ("3.3.1a", "The parallel fan has a 3 minute minimum run time.")}
    local = [Device(f"FLT-{n}-PF", "Parallel fan inlet filter, no sensor", "-", "M-302", [], "none (filter only, no BAS connection)")]
    v1 = V1Info(
        seq=[_x(f"SEQ: {d} controls @-ZT to the occupied and unoccupied setpoints", eq),
             _x(f"SEQ: {d} modulates @-DMP to hold @-FLOW at the primary airflow setpoint", eq),
             _x(f"SEQ: {d} starts @-FAN-C on heating demand and proves it with @-FAN-S", eq),
             _x(f"SEQ: {d} modulates @-HWV and limits @-DAT in heating", eq)],
        network=f"SEQ: {d} reads AHU-{n}-OCC-MODE from the BAS network",
        ghost_line=_x(f"SEQ: {d} closes @-ISO-V when the parallel fan fails", eq), ghost_tag=f"{eq}-ISO-V",
        alias=(f"{eq}-ZONE-T", f"{eq}-ZT"))
    return _system("pfp", eq, f"Parallel Fan-Powered Terminal Unit {eq}", "M-302", S, P, extras, local), p, v1


# ---------------------------------------------------------------------------
# 3. Series fan-powered terminal unit
# ---------------------------------------------------------------------------
def series_fpb(n: int, v: int) -> tuple[System, dict, V1Info]:
    eq = f"SFP-{n}"
    p = dict(occ_h=(70, 69)[v % 2], occ_c=(75, 75)[v % 2], unocc_h=60, unocc_c=85, vmin=(250, 300)[v % 2],
             vmax=(1100, 1500)[v % 2], dat_max=(90, 92)[v % 2])
    S = [
        Section("3.1", "Zone Temperature", [
            Para("3.1.1", "Occupied zone setpoints shall be {T:occ_h} heating and {T:occ_c} cooling; unoccupied setpoints shall be {T:unocc_h} heating and {T:unocc_c} cooling.",
                 "In the Occupied mode the setpoints are {T:occ_h} heating and {T:occ_c} cooling; unoccupied they are {T:unocc_h} heating and {T:unocc_c} cooling."),
            Para("3.1.2", _x("The zone temperature shall be the average of the three zone temperature sensors @-ZT1, @-ZT2 and @-ZT3.", eq),
                 _x("The controller uses the average of the three zone sensors @-ZT1, @-ZT2 and @-ZT3 as the zone temperature.", eq),
                 {"contra": _x("The controller uses the average of @-ZT1 and @-ZT2 as the zone temperature; @-ZT3 is for display only.", eq)}),
        ]),
        Section("3.2", "Series Fan", [
            Para("3.2.1", "The series fan shall run continuously in the Occupied mode and shall run on demand in the Setback and Setup modes.",
                 "The series fan runs all the time when occupied and on demand in Setback and Setup."),
            Para("3.2.2", "The series fan shall be proven on before the primary air damper opens above its minimum position.",
                 "The primary air damper stays at minimum until the series fan is proven on.",
                 {"interlock": ABSENT if v % 2 == 0 else "The primary air damper opens with the cooling loop; the series fan is started at the same time."}),
        ]),
        Section("3.3", "Primary Airflow and Heating", [
            Para("3.3.1", "The primary air damper shall hold the airflow setpoint between {F:vmin} and {F:vmax} as the cooling loop rises from 0 to 100 percent.",
                 "The primary air damper holds an airflow setpoint of {F:vmin} to {F:vmax} as the cooling loop goes from 0 to 100 percent."),
            Para("3.3.2", "The heating valve shall close whenever the series fan is off.",
                 "Whenever the series fan is off the heating valve is closed.",
                 {"interlock": "The heating valve modulates on the heating loop."}),
            Para("3.3.3", "In heating, the discharge air temperature shall be limited to {T:dat_max}.",
                 "In heating, discharge air temperature is held at or below {T:dat_max}."),
        ]),
        Section("3.4", "Alarms", [
            Para("3.4.1", "If the series fan status does not match its command for 15 seconds, a Level 2 alarm shall be set and the primary air damper shall go to its minimum position.",
                 "A Level 2 alarm is set and the primary air damper goes to minimum when the series fan status and command disagree for 15 seconds."),
        ]),
    ]
    d = f"DDC-SFP{n}"
    P = [
        Point(f"{eq}-ZT1", "Zone temperature 1", "AI", "temp", (40, 100), f"TS-{n}-Z1", d),
        Point(f"{eq}-ZT2", "Zone temperature 2", "AI", "temp", (40, 100), f"TS-{n}-Z2", d),
        Point(f"{eq}-ZT3", "Zone temperature 3", "AI", "temp", (40, 100), f"TS-{n}-Z3", d),
        Point(f"{eq}-DAT", "Discharge air temperature", "AI", "temp", (30, 130), f"TT-{n}-DA", d),
        Point(f"{eq}-FLOW", "Primary airflow", "AI", "flow", (0, 2000), f"FS-{n}-AF", d),
        Point(f"{eq}-DMP", "Primary damper command", "AO", "pct", (0, 100), f"DA-{n}-PA", d, bad_io="BO"),
        Point(f"{eq}-FAN-C", "Series fan start/stop", "BO", "bin", ("Off", "On"), f"M-{n}-FAN", d),
        Point(f"{eq}-FAN-S", "Series fan status", "BI", "bin", ("Off", "On"), f"CS-{n}-FAN", d, Alarm(2, "mismatch", delay=15), bad_io="AI"),
        Point(f"{eq}-HWV", "Heating valve command", "AO", "pct", (0, 100), f"VLV-{n}-HW", d, bad_io="BO"),
    ]
    extras = {"3.2.1": ("3.2.1a", "The series fan speed is set at balancing and is not changed by the controller.")}
    local = [Device(f"BD-{n}-INL", "Primary inlet balancing damper, manual", "-", "M-303", [], "none (manual damper, no BAS connection)")]
    v1 = V1Info(
        seq=[_x(f"SEQ: {d} averages @-ZT1, @-ZT2 and @-ZT3 for zone control", eq),
             _x(f"SEQ: {d} starts @-FAN-C and proves @-FAN-S before opening @-DMP", eq),
             _x(f"SEQ: {d} holds @-FLOW at the primary airflow setpoint", eq),
             _x(f"SEQ: {d} modulates @-HWV and limits @-DAT in heating", eq)],
        network=f"SEQ: {d} reads AHU-{n}-SF-STS from the BAS network",
        ghost_line=_x(f"SEQ: {d} resets the fan speed through @-FAN-SPD at balancing", eq), ghost_tag=f"{eq}-FAN-SPD",
        alias=(f"{eq}-DA-TEMP", f"{eq}-DAT"))
    return _system("sfp", eq, f"Series Fan-Powered Terminal Unit {eq}", "M-303", S, P, extras, local), p, v1


# ---------------------------------------------------------------------------
# 4. Dual-duct VAV terminal unit
# ---------------------------------------------------------------------------
def dual_duct(n: int, v: int) -> tuple[System, dict, V1Info]:
    eq = f"DDV-{n}"
    p = dict(occ_h=(70, 70)[v % 2], occ_c=(75, 76)[v % 2], unocc_h=60, unocc_c=85, cmax=(1000, 1300)[v % 2],
             hmax=(600, 800)[v % 2], vmin=(250, 300)[v % 2])
    S = [
        Section("3.1", "Zone Temperature", [
            Para("3.1.1", "Occupied zone setpoints shall be {T:occ_h} heating and {T:occ_c} cooling; unoccupied setpoints shall be {T:unocc_h} heating and {T:unocc_c} cooling.",
                 "Setpoints are {T:occ_h} heating and {T:occ_c} cooling when occupied, and {T:unocc_h} heating and {T:unocc_c} cooling when unoccupied."),
        ]),
        Section("3.2", "Deck Dampers", [
            Para("3.2.1", "The cold deck damper shall modulate from the minimum of {F:vmin} to its maximum of {F:cmax} as the cooling loop rises from 0 to 100 percent.",
                 "As the cooling loop goes from 0 to 100 percent, the cold deck damper moves from {F:vmin} up to {F:cmax}."),
            Para("3.2.2", "The hot deck damper shall modulate from the minimum of {F:vmin} to its maximum of {F:hmax} as the heating loop rises from 0 to 100 percent.",
                 "As the heating loop goes from 0 to 100 percent, the hot deck damper moves from {F:vmin} up to {F:hmax}."),
            Para("3.2.3", "The cold deck damper and the hot deck damper shall not both be above their minimum positions at the same time.",
                 "Only one deck damper is ever above its minimum position at a time."),
            Para("3.2.4", "Both deck dampers shall close to their minimum positions when the air handler supply fan is proven off.",
                 "When the air handler supply fan is proven off, both deck dampers go to minimum.",
                 {"interlock": ABSENT if v % 2 == 0 else "Both deck dampers go to minimum in the Unoccupied mode."}),
        ]),
        Section("3.3", "Discharge Air", [
            Para("3.3.1", _x("The discharge air temperature shall be the average of the two discharge air temperature sensors @-DAT1 and @-DAT2.", eq),
                 _x("Discharge air temperature is the average of the two sensors @-DAT1 and @-DAT2.", eq),
                 {"contra": _x("Discharge air temperature is read from @-DAT1; one sensor is enough downstream of the mixing section.", eq)}),
        ]),
        Section("3.4", "Alarms", [
            Para("3.4.1", "If total airflow stays below 70 percent of setpoint for 5 minutes while the air handler runs, a Level 3 low airflow alarm shall be set.",
                 "A Level 3 alarm is set when total airflow is under 70 percent of setpoint for 5 minutes with the air handler running."),
        ]),
    ]
    d = f"DDC-DDV{n}"
    P = [
        Point(f"{eq}-ZT", "Zone temperature", "AI", "temp", (40, 100), f"TS-{n}-Z", d),
        Point(f"{eq}-CFLOW", "Cold deck airflow", "AI", "flow", (0, 2000), f"FS-{n}-CD", d, Alarm(3, "belowpct", 70, 5)),
        Point(f"{eq}-HFLOW", "Hot deck airflow", "AI", "flow", (0, 2000), f"FS-{n}-HD", d),
        Point(f"{eq}-CDMP", "Cold deck damper command", "AO", "pct", (0, 100), f"DA-{n}-CD", d, bad_io="BO"),
        Point(f"{eq}-HDMP", "Hot deck damper command", "AO", "pct", (0, 100), f"DA-{n}-HD", d, bad_io="BO"),
        Point(f"{eq}-DAT1", "Discharge air temperature 1", "AI", "temp", (30, 130), f"TT-{n}-DA1", d),
        Point(f"{eq}-DAT2", "Discharge air temperature 2", "AI", "temp", (30, 130), f"TT-{n}-DA2", d),
    ]
    extras = {"3.2.3": ("3.2.3a", "The deck damper changeover waits 2 minutes in the deadband to avoid cycling.")}
    local = [Device(f"MX-{n}-DD", "Mixing section baffle, fixed", "-", "M-304", [], "none (fixed baffle, no BAS connection)")]
    v1 = V1Info(
        seq=[_x(f"SEQ: {d} controls @-ZT to the occupied and unoccupied setpoints", eq),
             _x(f"SEQ: {d} modulates @-CDMP on @-CFLOW and @-HDMP on @-HFLOW", eq),
             _x(f"SEQ: {d} averages @-DAT1 and @-DAT2 for discharge air temperature", eq)],
        network=f"SEQ: {d} reads AHU-{n}-SF-STS from the BAS network to close both deck dampers",
        ghost_line=_x(f"SEQ: {d} uses @-TFLOW as the total airflow for the low airflow alarm", eq), ghost_tag=f"{eq}-TFLOW",
        alias=(f"{eq}-ZONE-T", f"{eq}-ZT"))
    return _system("ddv", eq, f"Dual-Duct VAV Terminal Unit {eq}", "M-304", S, P, extras, local), p, v1


# ---------------------------------------------------------------------------
# 5. Dedicated outdoor air system with energy recovery wheel
# ---------------------------------------------------------------------------
def doas(n: int, v: int) -> tuple[System, dict, V1Info]:
    eq = f"DOAS-{n}"
    p = dict(sat_c=(65, 63)[v % 2], sat_h=(70, 68)[v % 2], oat_c=(65, 64)[v % 2], oat_h=(55, 50)[v % 2],
             frost=(20, 15)[v % 2], low_limit=(40, 38)[v % 2])
    S = [
        Section("3.1", "Start and Stop", [
            Para("3.1.1", "The outdoor air damper shall open, and the supply fan shall not start until the damper end switch proves the damper open.",
                 "The outdoor air damper opens first; the supply fan starts only after the end switch proves the damper open.",
                 {"interlock": "The outdoor air damper and the supply fan start together when the unit is enabled." if v % 2 == 0 else ABSENT}),
            Para("3.1.2", "The exhaust fan shall start 30 seconds after the supply fan is proven on.",
                 "The exhaust fan starts 30 seconds after the supply fan proves on."),
        ]),
        Section("3.2", "Energy Recovery", [
            Para("3.2.1", "The energy recovery wheel shall run only when the exhaust fan is proven on.",
                 "The energy recovery wheel runs only while the exhaust fan is proven on.",
                 {"interlock": "The energy recovery wheel runs whenever the supply fan runs."}),
            Para("3.2.2", "The wheel shall stop when the outdoor air temperature is between {T:oat_h} and {T:oat_c}, and shall slow down for frost protection below {T:frost}.",
                 "The wheel stops between {T:oat_h} and {T:oat_c} outdoor air temperature and slows for frost protection below {T:frost}."),
        ]),
        Section("3.3", "Supply Air Temperature", [
            Para("3.3.1", _x("Outdoor air temperature shall be the lower of the two outdoor air temperature sensors @-OAT1 and @-OAT2.", eq),
                 _x("The controller uses the lower reading of @-OAT1 and @-OAT2 as the outdoor air temperature.", eq)),
            Para("3.3.2", "The supply air temperature setpoint shall be {T:sat_c} in cooling and {T:sat_h} in heating.",
                 "Supply air temperature setpoint is {T:sat_c} in cooling and {T:sat_h} in heating."),
        ]),
        Section("3.4", "Safeties and Alarms", [
            Para("3.4.1", "A duct smoke detector shall stop both fans through a hardwired interlock and the BAS shall set a Level 1 alarm.",
                 "The duct smoke detector stops both fans through a hardwired interlock and the BAS sets a Level 1 alarm.",
                 {"interlock": "On a duct smoke detector alarm the BAS stops both fans and sets a Level 1 alarm."}),
            Para("3.4.2", "The low limit thermostat shall stop the supply fan, close the outdoor air damper and open the heating valve fully through a hardwired interlock when the air leaving the heating coil falls below {T:low_limit}.",
                 "Below {T:low_limit} leaving the heating coil, the low limit thermostat stops the supply fan, closes the outdoor air damper and opens the heating valve fully through a hardwired interlock."),
        ]),
    ]
    d = f"DDC-DOAS{n}"
    P = [
        Point(f"{eq}-OAT1", "Outdoor air temperature 1", "AI", "temp", (-40, 130), f"TT-{n}-OA1", d),
        Point(f"{eq}-OAT2", "Outdoor air temperature 2", "AI", "temp", (-40, 130), f"TT-{n}-OA2", d),
        Point(f"{eq}-SAT", "Supply air temperature", "AI", "temp", (30, 130), f"TT-{n}-SA", d, Alarm(3, "dev", 5, 15)),
        Point(f"{eq}-SF-C", "Supply fan start/stop", "BO", "bin", ("Off", "On"), f"VFD-{n}-SF", d),
        Point(f"{eq}-SF-S", "Supply fan status", "BI", "bin", ("Off", "On"), f"CS-{n}-SF", d, Alarm(2, "mismatch", delay=15), bad_io="AI"),
        Point(f"{eq}-EF-C", "Exhaust fan start/stop", "BO", "bin", ("Off", "On"), f"VFD-{n}-EF", d),
        Point(f"{eq}-EF-S", "Exhaust fan status", "BI", "bin", ("Off", "On"), f"CS-{n}-EF", d, Alarm(2, "mismatch", delay=15), bad_io="AI"),
        Point(f"{eq}-ERW-C", "Energy recovery wheel start/stop", "BO", "bin", ("Off", "On"), f"WM-{n}-ERW", d),
        Point(f"{eq}-OAD-ES", "Outdoor air damper end switch", "BI", "bin", ("Closed", "Open"), f"ES-{n}-OAD", d),
        Point(f"{eq}-CCV", "Cooling valve command", "AO", "pct", (0, 100), f"VLV-{n}-CC", d, bad_io="BO"),
        Point(f"{eq}-HCV", "Heating valve command", "AO", "pct", (0, 100), f"VLV-{n}-HC", d, bad_io="BO"),
        Point(f"{eq}-SD", "Duct smoke detector", "BI", "bin", ("Normal", "Alarm"), f"SD-{n}-SA", d, Alarm(1, "trip")),
        Point(f"{eq}-FZ", "Low limit thermostat", "BI", "bin", ("Normal", "Trip"), f"FZ-{n}-HC", d, Alarm(2, "trip")),
    ]
    extras = {"3.2.2": ("3.2.2a", "Wheel speed and frost protection limits are adjustable at the operator workstation.")}
    local = [Device(f"DPG-{n}-FLT", "Filter differential pressure gauge, local", "-", "M-305", [], "none (local gauge, no BAS connection)")]
    v1 = V1Info(
        seq=[_x(f"SEQ: {d} opens the outdoor air damper and waits for @-OAD-ES before starting @-SF-C", eq),
             _x(f"SEQ: {d} proves @-SF-S, then starts @-EF-C and proves @-EF-S", eq),
             _x(f"SEQ: {d} runs @-ERW-C while @-EF-S is proven on", eq),
             _x(f"SEQ: {d} uses the lower of @-OAT1 and @-OAT2 and modulates @-CCV and @-HCV to hold @-SAT", eq),
             _x(f"SEQ: {d} alarms on @-SD and @-FZ", eq)],
        network=f"SEQ: {d} reads BLDG-{n}-OCC-MODE from the BAS network",
        ghost_line=_x(f"SEQ: {d} slows the wheel through @-ERW-SPD for frost protection", eq), ghost_tag=f"{eq}-ERW-SPD",
        alias=(f"{eq}-SA-TEMP", f"{eq}-SAT"))
    return _system("doas", eq, f"Dedicated Outdoor Air System {eq}", "M-305", S, P, extras, local), p, v1


# ---------------------------------------------------------------------------
# 6. Condenser water system with cooling towers
# ---------------------------------------------------------------------------
def condenser_water(n: int, v: int) -> tuple[System, dict, V1Info]:
    eq = f"CWS-{n}"
    p = dict(cws=(85, 83)[v % 2], cws_min=(65, 68)[v % 2], heater=(40, 42)[v % 2], hi_alarm=(95, 92)[v % 2])
    S = [
        Section("3.1", "Condenser Water Pumps", [
            Para("3.1.1", "A condenser water pump shall start when its chiller is enabled, and the chiller shall not start until the pump is proven on.",
                 "Each condenser water pump starts when its chiller is enabled; the chiller waits for the pump to prove on."),
        ]),
        Section("3.2", "Cooling Tower Fans", [
            Para("3.2.1", "The tower fans shall modulate to hold the condenser water supply temperature at {T:cws}.",
                 "Tower fan speed is modulated to hold the condenser water supply temperature at {T:cws}."),
            Para("3.2.2", "A tower fan shall not run unless a condenser water pump is proven on.",
                 "Tower fans are locked out until a condenser water pump proves on."),
            Para("3.2.3", "A tower fan vibration switch shall stop its fan through a hardwired interlock and the BAS shall set a Level 2 alarm.",
                 "Each tower fan vibration switch stops its fan through a hardwired interlock and the BAS sets a Level 2 alarm."),
        ]),
        Section("3.3", "Bypass and Basin", [
            Para("3.3.1", "The tower bypass valve shall modulate to keep the condenser water supply temperature at or above {T:cws_min}.",
                 "The tower bypass valve modulates so the condenser water supply temperature stays at or above {T:cws_min}."),
            Para("3.3.2", "The basin heater shall run below {T:heater} basin temperature and shall not run when the basin low level switch is in alarm.",
                 "The basin heater runs below {T:heater} basin temperature and is locked out while the basin low level switch is in alarm."),
        ]),
        Section("3.4", "Alarms", [
            Para("3.4.1", "If the condenser water supply temperature is above {T:hi_alarm} for 10 minutes, a Level 3 alarm shall be set.",
                 "A Level 3 alarm is set when the condenser water supply temperature stays above {T:hi_alarm} for 10 minutes."),
        ]),
    ]
    da, db = f"DDC-CWS{n}A", f"DDC-CWS{n}B"
    P = [
        Point(f"{eq}-CT1-FAN-C", "Tower 1 fan start/stop", "BO", "bin", ("Off", "On"), f"VFD-{n}-CT1", da),
        Point(f"{eq}-CT1-FAN-S", "Tower 1 fan status", "BI", "bin", ("Off", "On"), f"VFD-{n}-CT1", da, Alarm(2, "mismatch", delay=15), bad_io="AI"),
        Point(f"{eq}-CT1-FAN-SPD", "Tower 1 fan speed command", "AO", "pct", (0, 100), f"VFD-{n}-CT1", da, bad_io="BO"),
        Point(f"{eq}-CT1-VIB", "Tower 1 fan vibration switch", "BI", "bin", ("Normal", "Trip"), f"VS-{n}-CT1", da, Alarm(2, "trip")),
        Point(f"{eq}-CT2-FAN-C", "Tower 2 fan start/stop", "BO", "bin", ("Off", "On"), f"VFD-{n}-CT2", da),
        Point(f"{eq}-CT2-FAN-S", "Tower 2 fan status", "BI", "bin", ("Off", "On"), f"VFD-{n}-CT2", da, Alarm(2, "mismatch", delay=15), bad_io="AI"),
        Point(f"{eq}-CT2-FAN-SPD", "Tower 2 fan speed command", "AO", "pct", (0, 100), f"VFD-{n}-CT2", da, bad_io="BO"),
        Point(f"{eq}-CT2-VIB", "Tower 2 fan vibration switch", "BI", "bin", ("Normal", "Trip"), f"VS-{n}-CT2", da, Alarm(2, "trip")),
        Point(f"{eq}-BASIN-T", "Basin water temperature", "AI", "temp", (20, 120), f"TT-{n}-BSN", da),
        Point(f"{eq}-BASIN-LVL", "Basin low level switch", "BI", "bin", ("Normal", "Low"), f"LS-{n}-BSN", da, Alarm(3, "trip")),
        Point(f"{eq}-HTR-C", "Basin heater enable", "BO", "bin", ("Off", "On"), f"HTR-{n}-BSN", da),
        Point(f"{eq}-CWS-T", "Condenser water supply temperature", "AI", "temp", (30, 130), f"TT-{n}-CWS", db, Alarm(3, "above", p["hi_alarm"], 10)),
        Point(f"{eq}-CWR-T", "Condenser water return temperature", "AI", "temp", (30, 130), f"TT-{n}-CWR", db),
        Point(f"{eq}-BYP-V", "Tower bypass valve command", "AO", "pct", (0, 100), f"VLV-{n}-BYP", db, bad_io="BO"),
        Point(f"{eq}-CWP1-C", "Condenser water pump 1 start/stop", "BO", "bin", ("Off", "On"), f"P-{n}-CWP1", db),
        Point(f"{eq}-CWP1-S", "Condenser water pump 1 status", "BI", "bin", ("Off", "On"), f"CS-{n}-CWP1", db, Alarm(2, "mismatch", delay=15), bad_io="AI"),
        Point(f"{eq}-CWP2-C", "Condenser water pump 2 start/stop", "BO", "bin", ("Off", "On"), f"P-{n}-CWP2", db),
        Point(f"{eq}-CWP2-S", "Condenser water pump 2 status", "BI", "bin", ("Off", "On"), f"CS-{n}-CWP2", db, Alarm(2, "mismatch", delay=15), bad_io="AI"),
    ]
    extras = {"3.2.1": ("3.2.1a", "Tower fans stage on in turn; the second fan starts when the first has run at full speed for 10 minutes.")}
    local = [Device(f"TG-{n}-CWS", "Condenser water supply thermometer, local", "-", "M-306", [], "none (local thermometer, no BAS connection)")]
    v1 = V1Info(
        seq=[_x(f"SEQ: {db} starts @-CWP1-C and @-CWP2-C with their chillers and proves @-CWP1-S and @-CWP2-S", eq),
             _x(f"SEQ: {da} modulates @-CT1-FAN-SPD and @-CT2-FAN-SPD to hold @-CWS-T", eq),
             _x(f"SEQ: {da} starts @-CT1-FAN-C and @-CT2-FAN-C only with a pump proven on and proves @-CT1-FAN-S and @-CT2-FAN-S", eq),
             _x(f"SEQ: {da} alarms on @-CT1-VIB and @-CT2-VIB", eq),
             _x(f"SEQ: {db} modulates @-BYP-V to keep @-CWS-T above the minimum and monitors @-CWR-T", eq),
             _x(f"SEQ: {da} runs @-HTR-C on @-BASIN-T and locks it out on @-BASIN-LVL", eq)],
        network=f"SEQ: {db} reads CHW-{n}-CH1-ENABLE from the BAS network",
        ghost_line=_x(f"SEQ: {da} opens @-MKUP-V when @-BASIN-LVL shows low", eq), ghost_tag=f"{eq}-MKUP-V",
        alias=(f"{eq}-CW-SUPPLY-T", f"{eq}-CWS-T"))
    return _system("cwp", eq, f"Condenser Water System {eq}", "M-306", S, P, extras, local), p, v1


TEMPLATES = {"vav_cool": vav_cooling, "pfp": parallel_fpb, "sfp": series_fpb, "ddv": dual_duct, "doas": doas,
             "cwp": condenser_water}
