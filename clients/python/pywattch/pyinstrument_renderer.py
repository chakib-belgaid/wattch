"""pyinstrument plugin: print a pyinstrument profile in joules.

`EnergyRenderer` is a pyinstrument renderer. Pass it to the pyinstrument
command line with ``-r``::

    pyinstrument -r pywattch.pyinstrument_renderer.EnergyRenderer app.py

or to ``Profiler.output()``::

    renderer = EnergyRenderer()  # starts the energy meter
    with Profiler() as profiler:
        workload()
    print(profiler.output(renderer))  # stops the meter, prints joules

The renderer owns a Wattch `EnergyMeter`. It starts the meter when it is
created and stops it on the first `render()`. The pyinstrument command line
creates the renderer before it runs the program and renders after, so the
energy window covers the profiled run. Each frame then gets the measured
total multiplied by its share of the root frame's time: a
``time_share_estimate``, not a per-function measurement (see
`pywattch.profiler`).

`JoulesRenderer` is the same output for energy measured elsewhere: it takes
the joules as arguments and owns no meter. `EnergyProfiler.render_text()`
uses it.

Both are pyinstrument's `ConsoleRenderer` with joules in place of seconds,
so pyinstrument's options still apply (``--show``, ``--hide``, ``-p flat``,
``-p time=percent_of_total``, colour, unicode). Wattch options go through
``-p``: ``-p socket_path=/path/to/wattch.sock -p interval_ms=10``.

Requires the `profiler` extra: ``pip install pywattch[profiler]``.
"""

from __future__ import annotations

import time
from typing import Any

from pyinstrument.frame import Frame
from pyinstrument.renderers import ConsoleRenderer
from pyinstrument.session import Session

from .errors import WattchError
from .meter import EnergyMeter
from .profiler import ATTRIBUTION_LABEL, summarize_trace


class JoulesRenderer(ConsoleRenderer):
    """pyinstrument console renderer that prices frames with given joules."""

    def __init__(
        self,
        total_joules: float = 0.0,
        energy_by_domain: dict[str, float] | None = None,
        **console_options: Any,
    ) -> None:
        """
        :param total_joules: Energy measured over the profiled session.
        :param energy_by_domain: Joules per energy domain, listed in the header.
        :param console_options: Passed to pyinstrument's `ConsoleRenderer`.
        """
        super().__init__(**console_options)
        self.total_joules = total_joules
        self.energy_by_domain: dict[str, float] = dict(energy_by_domain or {})

    def render_preamble(self, session: Session) -> str:
        lines = [
            f"Energy: {self.total_joules:.4f} J "
            f"(attribution: {ATTRIBUTION_LABEL}, not a per-function measurement)"
        ]
        lines += [
            f"  {domain}: {joules:.4f} J"
            for domain, joules in sorted(self.energy_by_domain.items())
        ]
        return super().render_preamble(session) + "\n".join(lines) + "\n\n"

    def frame_joules(self, frame_time: float) -> float:
        """Joules attributed to `frame_time` seconds of the rendered root."""
        root_time = self.root_frame.time
        if root_time <= 0:
            return 0.0
        return self.total_joules * frame_time / root_time

    def frame_description(
        self,
        frame: Frame,
        *,
        override_time: float | None = None,
        **_ignored: Any,
    ) -> str:
        # Same layout as ConsoleRenderer.frame_description, with joules in
        # place of seconds. `_ignored` absorbs `precision` (pyinstrument 5.1+),
        # which is sized for seconds, not joules.
        frame_time = override_time if override_time is not None else frame.time
        time_color = self._ansi_color_for_time(frame_time)

        if self.time == "percent_of_total":
            value = f"{self.frame_proportion_of_total_time(frame_time) * 100:.1f}%"
        else:
            value = f"{self.frame_joules(frame_time):.4f} J"
        value_str = f"{time_color}{value}{self.colors.end}"

        class_name = frame.class_name
        function_name = (
            f"{class_name}.{frame.function}" if class_name else frame.function
        )
        function_color = self._ansi_color_for_name(frame)
        function_str = f"{function_color}{function_name}{self.colors.end}"

        code_position_short = frame.code_position_short()
        code_position_str = (
            f"{self.colors.faint}{code_position_short}{self.colors.end}"
            if code_position_short
            else ""
        )
        return f"{value_str} {function_str}  {code_position_str}"


class EnergyRenderer(JoulesRenderer):
    """`JoulesRenderer` that measures its own joules with an `EnergyMeter`."""

    def __init__(
        self,
        socket_path: str | None = None,
        interval_ms: int = 10,
        **console_options: Any,
    ) -> None:
        """
        :param socket_path: Wattch daemon socket; auto-detected when omitted.
        :param interval_ms: Energy meter sampling interval (see `EnergyMeter`).
        :param console_options: Passed to pyinstrument's `ConsoleRenderer`.
        """
        super().__init__(**console_options)
        self._measured = False
        self._meter = EnergyMeter(socket_path=socket_path, interval_ms=interval_ms)
        self._meter_started_at = time.time()
        try:
            self._meter.start(tag="profile")
        except WattchError as exc:
            # pyinstrument reports MisconfigurationError as a renderer option
            # error instead of a traceback.
            raise ConsoleRenderer.MisconfigurationError(
                f"cannot start the Wattch energy meter: {exc}"
            ) from exc

    def render(self, session: Session) -> str:
        if not self._measured:
            self._meter.stop()
            self.total_joules, self.energy_by_domain = summarize_trace(
                self._meter.get_trace()
            )
            self._measured = True
        if session.start_time < self._meter_started_at:
            raise WattchError(
                "this pyinstrument session started before the energy meter, so "
                "its energy was not measured; create EnergyRenderer before the "
                "profiler starts (a saved session cannot be priced afterwards)"
            )
        return super().render(session)
