# -*- coding: utf-8 -*-
"""
dss_engine.py
-------------
Backend-selecting factory for reaching the OpenDSS engine, duck-typed to the
COM object names used by power_flow_sim_daily_EV_STO_DG_deploy.py:

    DSSobj.AllowForms = False
    DSSobj.Start(0)
    DSStext    = DSSobj.Text
    DSStext.Command = "..."
    DSStext.Result
    DSScircuit = DSSobj.ActiveCircuit
    DSScircuit.Solution.Solve()
    DSScircuit.Solution.Converged

and, for reading load voltages (load_voltage.py) and line ratings:

    DSScircuit.SetActiveElement(name), DSScircuit.ActiveCktElement
        (Name, BusNames, NodeOrder, NumPhases, NormalAmps)
    DSScircuit.SetActiveBus(name), DSScircuit.ActiveBus.kVBase
    DSScircuit.Loads (AllNames, Name, kV, IsDelta)
    DSScircuit.Monitors (Name, SampleCount, Header, Channel(i))

and, for the stepped solve (solve_steps.py):

    DSScircuit.Solution.Iterations, DSScircuit.Solution.ControlIterations
    DSScircuit.TotalPower, DSScircuit.Losses
    DSScircuit.AllElementNames, DSScircuit.AllElementLosses
    DSScircuit.FirstPCElement(), DSScircuit.NextPCElement()
    DSScircuit.Solution.EventLog, DSScircuit.AllNodeNames, DSScircuit.AllBusVmagPu

Windows keeps the real comtypes COM object (behaviour unchanged). Any other
platform gets a thin adapter over opendssdirect. Select with sys.platform,
override with the DSS_BACKEND=com|direct env var for cross-platform testing.

AllowForms/Command/Result/Converged are Python properties on the direct-mode
adapter, not methods, specifically so `DSScircuit.Solution.Converged` (no
parens) returns the real bool on both backends. opendssdirect exposes these
as callables; a missing pair of parens there silently returns a truthy bound
method instead of raising. Routing through a property makes that mistake
structurally impossible on the call sites that use this shim.
"""
import os
import sys


class _DirectText:
    """Adapts opendssdirect's Text.Command()/Text.Result() to COM's settable
    .Command / readable .Result property pair."""

    def __init__(self, dss_module):
        self._dss = dss_module
        self._result = ""

    @property
    def Command(self):
        return self._result

    @Command.setter
    def Command(self, cmd):
        self._dss.Text.Command(cmd)
        self._result = self._dss.Text.Result()

    @property
    def Result(self):
        return self._result


class _DirectSolution:
    """Adapts opendssdirect's Solution.* methods to COM's property-style access."""

    def __init__(self, dss_module):
        self._dss = dss_module

    def Solve(self):
        self._dss.Solution.Solve()

    @property
    def Converged(self):
        return bool(self._dss.Solution.Converged())

    @property
    def Iterations(self):
        return self._dss.Solution.Iterations()

    @property
    def ControlIterations(self):
        return self._dss.Solution.ControlIterations()

    @property
    def EventLog(self):
        return self._dss.Solution.EventLog()

    @property
    def Mode(self):
        return self._dss.Solution.Mode()

    @property
    def Number(self):
        return self._dss.Solution.Number()

    @property
    def StepSize(self):
        return self._dss.Solution.StepSize()


class _DirectMonitors:
    """Adapts opendssdirect's Monitors.* to COM's Name / SampleCount / Header / Channel."""

    def __init__(self, dss_module):
        self._dss = dss_module

    @property
    def Name(self):
        return self._dss.Monitors.Name()

    @Name.setter
    def Name(self, value):
        self._dss.Monitors.Name(value)

    @property
    def SampleCount(self):
        return self._dss.Monitors.SampleCount()

    @property
    def Header(self):
        return self._dss.Monitors.Header()

    def Channel(self, index):
        return self._dss.Monitors.Channel(index)


class _DirectLoads:
    """Adapts opendssdirect's Loads.* to COM's AllNames / Name / kV / IsDelta."""

    def __init__(self, dss_module):
        self._dss = dss_module

    @property
    def AllNames(self):
        return self._dss.Loads.AllNames()

    @property
    def Name(self):
        return self._dss.Loads.Name()

    @Name.setter
    def Name(self, value):
        self._dss.Loads.Name(value)

    @property
    def kV(self):
        return self._dss.Loads.kV()

    @property
    def IsDelta(self):
        return self._dss.Loads.IsDelta()


class _DirectCktElement:
    """Adapts opendssdirect's CktElement.* to COM's ActiveCktElement properties."""

    def __init__(self, dss_module):
        self._dss = dss_module

    @property
    def Name(self):
        return self._dss.CktElement.Name()

    @property
    def BusNames(self):
        return self._dss.CktElement.BusNames()

    @property
    def NodeOrder(self):
        return self._dss.CktElement.NodeOrder()

    @property
    def NumPhases(self):
        return self._dss.CktElement.NumPhases()

    @property
    def NormalAmps(self):
        return self._dss.CktElement.NormalAmps()


class _DirectBus:
    """Adapts opendssdirect's Bus.kVBase to COM's ActiveBus.kVBase."""

    def __init__(self, dss_module):
        self._dss = dss_module

    @property
    def kVBase(self):
        return self._dss.Bus.kVBase()


class _DirectCircuit:
    def __init__(self, dss_module):
        self._dss = dss_module
        self.Solution = _DirectSolution(dss_module)
        self.Monitors = _DirectMonitors(dss_module)
        self.Loads = _DirectLoads(dss_module)
        self.ActiveCktElement = _DirectCktElement(dss_module)
        self.ActiveBus = _DirectBus(dss_module)

    def SetActiveElement(self, name):
        return self._dss.Circuit.SetActiveElement(name)

    def SetActiveBus(self, name):
        return self._dss.Circuit.SetActiveBus(name)

    @property
    def TotalPower(self):
        return self._dss.Circuit.TotalPower()

    @property
    def Losses(self):
        return self._dss.Circuit.Losses()

    @property
    def AllElementNames(self):
        return self._dss.Circuit.AllElementNames()

    @property
    def AllElementLosses(self):
        return self._dss.Circuit.AllElementLosses()

    @property
    def AllNodeNames(self):
        return self._dss.Circuit.AllNodeNames()

    @property
    def AllBusVmagPu(self):
        # opendssdirect names it AllBusMagPu
        return self._dss.Circuit.AllBusMagPu()

    def FirstPCElement(self):
        return self._dss.Circuit.FirstPCElement()

    def NextPCElement(self):
        return self._dss.Circuit.NextPCElement()


class _DirectEngine:
    """opendssdirect-backed stand-in for the COM DSSobj (OpenDSSEngine.DSS)."""

    def __init__(self):
        import opendssdirect as dss_module
        self._dss = dss_module
        # Classic OpenDSS (the COM engine) reports a script error and keeps
        # running the rest of the script; DSS C-API aborts at the first error by
        # default. The deploy's PVSystems reference an undefined XYCurve "myEff",
        # which COM tolerates, so match COM here.
        dss_module.Error.EarlyAbort(False)
        self.Text = _DirectText(dss_module)
        self.ActiveCircuit = _DirectCircuit(dss_module)

    @property
    def AllowForms(self):
        return self._dss.Basic.AllowForms()

    @AllowForms.setter
    def AllowForms(self, value):
        self._dss.Basic.AllowForms(value)

    def Start(self, x=0):
        return self._dss.Basic.Start(x)


def create_dss_engine(backend=None):
    """Factory: return an object duck-typed to the COM OpenDSSEngine.DSS root object.

    backend: "com" | "direct" | None (auto-detect: win32 -> com, else -> direct).
    Override via the DSS_BACKEND env var for cross-platform testing.
    """
    backend = backend or os.environ.get("DSS_BACKEND") or ("com" if sys.platform == "win32" else "direct")
    if backend == "com":
        import comtypes.client as cc
        return cc.CreateObject("OpenDSSEngine.DSS")
    if backend == "direct":
        return _DirectEngine()
    raise ValueError(f"Unknown DSS_BACKEND: {backend!r} (expected 'com' or 'direct')")
