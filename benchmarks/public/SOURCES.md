# Public benchmark sources

The public benchmark is synthetic. Every tag, value, device, sheet, sentence and planted error in it was
written for this project by `tools/make_public_bench.py` and `tools/bench_templates.py`. No text, drawing or
points list from any real project, site, client, company or person is used, and none is named. Tags use
generic system prefixes (VAV, PFP, SFP, DDV, DOAS, CWS) and generic controller names (DDC-...).

No new outside text was used. The public documents already listed in `validation/v2/SOURCES.md` shaped the
format, and nothing was copied from them:

| source | how it shaped this benchmark |
|---|---|
| UFGS 23 09 00 Instrumentation and Control for HVAC (US Government work) | The points schedule columns (point name, description, DDC hardware identifier, I/O type, units, range, alarm), the alarm wording style, and the rule that a DDC hardware identifier is the same on every document. |
| UFGS 23 09 23.02 BACnet Direct Digital Control for HVAC (US Government work) | Binary and analog input and output types, and that every scheduled point is provided as shown. |
| VA Section 23 09 23 Direct-Digital Control System for HVAC (US Government work) | The kind of hardwired safeties a controls specification asks for (smoke detector shutdown, low limit thermostat, vibration switch). |
| ASHRAE Guideline 36 style sequences, as implemented in the BSD licensed Modelica Buildings Library | The style of sequence used for terminal units and outdoor air units: modes, airflow setpoints that follow the cooling and heating loops, fan proving before heating, alarms on status mismatch and low airflow. Guideline 36 text itself is not used (ASHRAE copyright, no reuse grant). |

The six system types (cooling-only VAV terminal unit, parallel and series fan-powered terminal units,
dual-duct VAV terminal unit, dedicated outdoor air system with energy recovery, condenser water system with
cooling towers) are ordinary HVAC systems. Their sequences here are written in plain new sentences.

The v1 drawing files use the same synthetic drawing grammar as the fixtures and evaluation sets
(`tools/make_fixtures.py`); the v2 files use the same layout as test set v2 (`tools/make_v2_sets.py`).
