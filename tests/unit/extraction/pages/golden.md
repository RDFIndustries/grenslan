# Measuring River Flow

River discharge is the volume of water that passes a cross-section per unit time.
See the [ISO 748 standard](https://example.test/standards/iso-748).

## The velocity-area method

- Measure the width of each section.
  - Use a tape across the channel.
- Measure the depth at the midpoint.

> Field teams repeat each measurement twice.

```python
q = sum(width * depth * velocity for width, depth, velocity in sections)
```

## Worked example

| Section | Depth (m) |
|---------|-----------|
| 1       | 0.4       |
| 2       | 0.8       |

More in the [examples](/notes/discharge-examples) note.
