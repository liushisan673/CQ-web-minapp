---
name: rlc-circuit-drawing-generator
description: Generates RLC circuit diagrams from text descriptions using Schemdraw. Use this skill when the user wants to create circuit drawings for educational purposes, particularly for AC/DC circuits with resistors, capacitors, inductors, and power sources.
---

# RLC Circuit Drawing Generator

This skill generates professional circuit diagrams from natural language descriptions using Python's Schemdraw library.

## When to Use This Skill

- User asks to draw or create a circuit diagram
- User describes a circuit with resistors, capacitors, inductors, or power sources
- User needs an educational circuit illustration
- User wants to visualize an RLC circuit topology

## Workflow

1. **Parse the circuit description** - Identify components, values, and topology
2. **Determine layout** - Series, parallel, or mixed arrangement
3. **Generate Schemdraw code** - Create Python script using library conventions
4. **Render to image** - Execute script to produce SVG output

## Input Format

Users can describe circuits in natural language:
- "Draw a series RLC circuit with R=100Ω, L=10mH, C=1μF powered by 12V DC"
- "Create an RC low-pass filter with a 10kΩ resistor and 100nF capacitor"
- "Show a parallel LC circuit with L=1mH and C=100pF"

## Layout Convention

**Preferred layout**: Vertical component arrangement on the right side.

```
    ┌───────────────────┐
    │                   │
   (+)                [R₁]
  (SRC)                 │
   (-)                [L₁]
    │                   │
    └────────⏚────────[C₁]
           (GND)        │
                        │
```

- **Power source**: Vertical on left side, positive terminal on top
- **Components**: Arranged vertically on the right side using `.down()`
- **Ground**: Reference point on the return path (bottom)
- **Labels**: Include component designators and values (R₁  10kΩ) - use default positioning

## 初中物理教材电路图规范（必须遵守）

- 统一使用 **Schemdraw** 生成矢量图，禁止用 Pillow 手绘坐标或自造 SVG 替代标准符号（仅当环境确实缺少 schemdraw 时才允许降级，并明确说明）。
- 黑白线稿、白底，不加阴影/渐变/实物照片；导线横平竖直，尽量不交叉。
- T 形分支或导线连通处用 `elm.Dot()` 打黑点；仅交叉不连通不打点。
- 元件符号必须使用 Schemdraw 对应标准件：
  - 定值电阻：`elm.ResistorIEC()`（长方形，不用锯齿折线）
  - 滑动变阻器：`elm.PotentiometerIEC()`（长方形电阻体 + 箭头滑片；按题意接上下接线端）
  - 灯泡：`elm.Lamp2()`（圆圈内画叉）
  - 电流表：`elm.MeterA()`（圆圈内 A，串联接入）
  - 电压表：`elm.MeterV()`（圆圈内 V，并联在被测元件两端）
  - 电源：`elm.BatteryCell()`（一长一短竖线，长线为正极）或按题意用 `elm.Battery()`
  - 开关：`elm.Switch()`
- 导线的起点/终点必须接在元件锚点上，**严禁用一条直线穿过电阻/变阻器/电表等符号内部**；用上一条元件 `.end` 作为下一条导线的起点。
- 电表符号必须直接画在图中，不用“？”代替，不让学生补画电流表/电压表；图内不写答案和解析。
- 元件标注（`R₁`、`S`、`A`、`V`）放在元件外侧，不压线；电源通常放左侧，正极朝上。
- 生成后自检：符号正确、无导线画穿符号、分支节点已打点、图与题干一致。

## Schemdraw Code Generation

Use the bundled references for syntax:
- `references/schemdraw-guide.md` - Component elements and methods
- `references/circuit-patterns.md` - Common topology templates

### Basic Structure (Vertical Layout - Preferred)

**Important**: The ground must be connected to the source negative terminal to form a complete circuit.

**Labeling**: Use `.label('text')` without specifying `loc` - Schemdraw's default positioning handles placement intelligently based on element orientation.

```python
import schemdraw
import schemdraw.elements as elm

with schemdraw.Drawing() as d:
    d.config(unit=3, fontsize=12)

    # Start with power source (vertical, positive up)
    source = d.add(elm.SourceV().up().label('V₁\n12V'))

    # Top rail to the right
    d += elm.Line().right().length(5).at(source.end)

    # Components arranged vertically using .down()
    d += elm.Resistor().down().label('R₁  100Ω')
    d += elm.Inductor().down().label('L₁  10mH')
    d += elm.Capacitor().down().label('C₁  1μF')

    # Return path with ground
    d += elm.Line().left().length(3)
    d += elm.Ground()

    # Connect back to source negative terminal
    d += elm.Line().left().tox(source.start)
    d += elm.Line().up().toy(source.start)

    d.save('circuit.svg')
```

## Rendering

After generating the Schemdraw code, save it to a `.py` file. 推荐直接输出 JPG（脚本内部先用 Schemdraw SVG 后端绘制，再转为 1600px 宽 JPG，避免低分辨率）：

```bash
python scripts/render_circuit.py circuit_code.py output.jpg
```

也可以分两步（SVG → 1600px JPG）：

```bash
python scripts/render_circuit.py circuit_code.py output.svg
python scripts/svg_to_jpg.py --input output.svg --output output.jpg --width 1600
```

The converter keeps line art crisp at 13 cm width.

## Components Reference

| Component | Element | Typical Values |
|-----------|---------|----------------|
| DC Source | `elm.SourceV()` | 1V - 24V |
| AC Source | `elm.SourceSin()` | 120V, 60Hz |
| Battery | `elm.Battery()` | 1.5V, 9V, 12V |
| Resistor | `elm.Resistor()` | Ω, kΩ, MΩ |
| Capacitor | `elm.Capacitor()` | pF, nF, μF |
| Inductor | `elm.Inductor()` | μH, mH, H |
| Ground | `elm.Ground()` | - |

## Output

- **Default format**: SVG (scalable, web-friendly)
- **Alternatives**: PNG, PDF (specify in render command)
- **Location**: Same directory as the Schemdraw script, or user-specified path

## Example Files

See `assets/examples/` for working templates:
- `simple-resistive.py` - Basic resistor circuit
- `rc-series.py` - RC series circuit
- `rl-series.py` - RL series circuit
- `rlc-series.py` - Full RLC series circuit
- `rlc-parallel.py` - Parallel RLC circuit
