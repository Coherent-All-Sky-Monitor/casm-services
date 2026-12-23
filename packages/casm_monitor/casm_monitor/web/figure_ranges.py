"""Export the artists already drawn in a visibility figure for local range zoom.

This is presentation data, not a second scientific calculation. Mesh colours,
cell edges, missing values, line breaks and estimators come from Matplotlib.
Only an opened detailed figure fetches the immutable sidecar.
"""
import base64
import io

import numpy as np


def figure_ranges(fig, *, dpi=130, time_tz='UTC', time_origin=None):
    from matplotlib.collections import QuadMesh
    from matplotlib.colors import to_hex
    from matplotlib.dates import DateConverter, _SwitchableDateConverter
    from PIL import Image

    old_dpi = fig.dpi
    try:
        fig.set_dpi(dpi)
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        crop = fig.get_tightbbox(renderer).padded(.1)

        def bounds(box):
            return [(box.x0/dpi-crop.x0)/crop.width,
                    (crop.y1-box.y1/dpi)/crop.height,
                    box.width/dpi/crop.width, box.height/dpi/crop.height]

        def numbers(a):
            a = np.asarray(a, dtype=float)
            return np.where(np.isfinite(a), a, None).tolist()

        panels = []
        for ax in fig.axes:
            if not ax.get_visible() or not ax.axison or getattr(ax, '_colorbar', None):
                continue
            lines = []
            for line in ax.lines:
                if not line.get_visible() or line.get_transform() != ax.transData:
                    continue
                xy = line.get_xydata()
                lines.append(dict(x=numbers(xy[:, 0]), y=numbers(xy[:, 1]),
                                  color=to_hex(line.get_color()), width=float(line.get_linewidth()),
                                  dash=line.get_linestyle() in ('--', '-.', ':'),
                                  connected=line.get_linestyle() not in ('None', '', ' '),
                                  marker=line.get_marker() not in ('None', '', ' ', None)))
            meshes = []
            for mesh in ax.collections:
                if not isinstance(mesh, QuadMesh) or not mesh.get_visible():
                    continue
                coordinates = mesh.get_coordinates()
                x, y = coordinates[0, :, 0], coordinates[:, 0, 1]
                rgba = mesh.to_rgba(mesh.get_array(), bytes=True).reshape(len(y)-1, len(x)-1, 4)
                # Canvas sources run left-to-right, top-to-bottom.
                if x[0] > x[-1]:
                    x, rgba = x[::-1], rgba[:, ::-1]
                if y[0] < y[-1]:
                    y, rgba = y[::-1], rgba[::-1]
                output = io.BytesIO()
                Image.fromarray(rgba).save(output, format='PNG')
                meshes.append(dict(x=numbers(x), y=numbers(y),
                                   src='data:image/png;base64,'+base64.b64encode(output.getvalue()).decode()))
            if not lines and not meshes:
                continue
            ticks = [*ax.get_xticklabels(), *ax.get_yticklabels(),
                     ax.xaxis.get_offset_text(), ax.yaxis.get_offset_text()]
            converter = ax.xaxis.get_converter()
            clock = (dict(origin=0, scale=86400) if isinstance(converter, (DateConverter, _SwitchableDateConverter))
                     else dict(origin=float(time_origin), scale=3600)
                     if time_origin is not None and ('UTC' in ax.get_xlabel() or 'local' in ax.get_xlabel())
                     else None)
            panels.append(dict(bounds=bounds(ax.get_window_extent(renderer)),
                               tick_boxes=[bounds(t.get_window_extent(renderer)) for t in ticks if t.get_visible() and t.get_text()],
                               xlim=numbers(ax.get_xlim()), ylim=numbers(ax.get_ylim()),
                               xscale=ax.get_xscale(), yscale=ax.get_yscale(),
                               xlabel=ax.get_xlabel(), ylabel=ax.get_ylabel(),
                               time=clock, time_tz=time_tz, lines=lines, meshes=meshes,
                               face=to_hex(ax.get_facecolor())))
        return dict(version=1, width=round(crop.width*dpi), height=round(crop.height*dpi), panels=panels)
    finally:
        fig.set_dpi(old_dpi)
