# FSx ONTAP Scaling Simulator

Interactive Jupyter notebook to simulate scaling behavior and identify cooldown trap scenarios.

## Setup

```bash
# Install dependencies
pip install -r requirements-notebook.txt

# Launch Jupyter
jupyter notebook scaling_simulator.ipynb
```

## Features

### Interactive Simulator
Adjust sliders to see real-time impact:
- **File system size** (1 GiB → 100 TiB)
- **Growth rate** (0.1% → 200% per day)
- **Base increment** (10% → 100%)
- **Cooldown period** (1h → 24h)
- **Max increment cap** (10% → 500%)

Shows:
- Which multiplier category applies (0.8x to 5.0x)
- Calculated increment before and after cap
- New capacity after scaling
- **Hours** until next threshold (not days)
- Whether you'll hit a cooldown trap
- Safety margin or gap in hours

## Understanding Cooldown Traps

A **cooldown trap** occurs when:
1. You scale the file system
2. Growth continues at the same rate
3. You hit the 80% threshold again BEFORE the cooldown period expires
4. You're stuck waiting for cooldown to pass

**Example trap scenario:**
- 5 TiB file system
- 15% growth per day
- Scales by 30% (rapid growth multiplier)
- New size: 6.5 TiB
- Hours to next threshold: ~4.8 hours
- Cooldown: 6 hours
- **Result:** Trapped for 1.2 hours

## Acceleration Detection

The simulator uses the same logic as the Lambda function:
- Calculates 7-day average growth rate
- Calculates recent 24-hour growth rate
- Uses whichever is **higher** to catch sudden spikes

This prevents underestimating growth when activity starts mid-window (e.g., data migration starting on day 6).

## Recommendations

Based on simulation results:
- Small file systems (<5 TiB) with high growth (>10%/day) are most vulnerable
- For extreme growth scenarios (>20%/day), consider raising `MaxIncrementPercent` above 100%
- Consider lowering the alarm threshold (e.g., 70% instead of 80%) for high-growth workloads
- Or reduce the cooldown period (but be careful of FSx API rate limits)
