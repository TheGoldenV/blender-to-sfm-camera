# Run with SFM's Python 2.7: hosts the real sfm_claude_bridge in a Qt event loop with stub
# sfm / sfmApp / sfmUtils / vs modules, so the bridge can be tested without SFM.
# The stubs mirror the live structure found in SFM: animation-set channels live in a
# DmeChannelsClip whose timeFrame starts at -5 s (shot t=0 == log t=5).
import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from PySide import QtCore

port = int(sys.argv[1])
CLIP_START = -5.0


class Vec(object):
    def __init__(self, x=0, y=0, z=0):
        self.x, self.y, self.z = x, y, z


class Quat(object):
    def __init__(self, x=0, y=0, z=0, w=1):
        self.x, self.y, self.z, self.w = x, y, z, w


class Time(object):
    def __init__(self, s):
        self.s = float(s)

    def GetSeconds(self):
        return self.s


class El(object):
    def __init__(self, name, type_="DmElement", **kw):
        self._n = name
        self._t = type_
        self.__dict__.update(kw)

    def GetName(self):
        return self._n

    def GetTypeString(self):
        return self._t


class Layer(object):
    def __init__(self):
        self.k = []  # sorted [(t, v)]

    def GetKeyCount(self):
        return len(self.k)

    def GetKeyTime(self, i):
        return Time(self.k[i][0])

    def GetKeyValue(self, i):
        return self.k[i][1]

    def RemoveKey(self, i, n=1):
        del self.k[i:i + n]


class Log(object):
    def __init__(self):
        self.layer = Layer()

    def GetNumLayers(self):
        return 1

    def GetLayer(self, i):
        return self.layer

    def InsertKey(self, t, v):
        self.layer.k = sorted([kv for kv in self.layer.k if abs(kv[0] - t.s) > 1e-4] + [(t.s, v)],
                              key=lambda kv: kv[0])
        return 0

    def GetValue(self, t):  # hold previous key (enough for tests)
        val = None
        for kt, kv in self.layer.k:
            if kt <= t.s + 1e-9 or val is None:
                val = kv
        return val


def chan(name, src, src_attr, target, attr):
    return El(name, "DmeChannel", fromElement=src, fromAttribute=src_attr, toElement=target,
              toAttribute=attr, log=Log())


xf = El("transform", "DmeTransform", position=Vec(1, 2, 3), orientation=Quat())
root = El("rootTransform", "DmeTransformControl", valuePosition=Vec(), valueOrientation=Quat())
root.positionChannel = chan("rootTransform_pos", root, "valuePosition", xf, "position")
root.orientationChannel = chan("rootTransform_rot", root, "valueOrientation", xf, "orientation")
anim = El("glados", "DmeAnimationSet",
          gameModel=El("gm", "DmeGameModel", modelName="models/npcs/glados/glados.mdl", transform=xf),
          controls=[root])
cam_el = El("camera2", "DmeCamera", fieldOfView=50.0, transform=El("t", position=Vec(), orientation=Quat()))
cam_set = El("camera2", "DmeAnimationSet", camera=cam_el, controls=[])
chclip = El("glados", "DmeChannelsClip",
            timeFrame=El("tf", "DmeTimeFrame", start=Time(CLIP_START), offset=Time(0), scale=1.0),
            channels=[root.positionChannel, root.orientationChannel])
shot = El("shot1", "DmeFilmClip", mapname="maps/sfm_sp_a2_core.bsp", animationSets=[anim, cam_set],
          camera=None, timeFrame=El("tf", "DmeTimeFrame", start=Time(0), offset=Time(0), scale=1.0),
          trackGroups=[El("channelTrackGroup", "DmeTrackGroup",
                          tracks=[El("animSetEditorChannels", "DmeTrack", children=[chclip])])])
shot.GetStartTime = lambda: Time(0.0)
shot.GetDuration = lambda: Time(60.0)


def _set_camera(c):
    shot.camera = c
shot.SetCamera = _set_camera

head = {"t": 0.0}


def set_head(t_movie):
    head["t"] = float(t_movie)
    t_log = head["t"] - CLIP_START
    for ch in chclip.channels:  # evaluate channels like SFM playback
        v = ch.log.GetValue(Time(t_log))
        if v is not None:
            setattr(ch.fromElement, ch.fromAttribute, v)
            setattr(ch.toElement, ch.toAttribute, v)


vs = types.ModuleType("vs")
vs.Vector, vs.Quaternion, vs.DmeTime_t = Vec, Quat, Time
sfm = types.ModuleType("sfm")
sfm.GetCurrentShot = lambda: shot
sfmApp = types.ModuleType("sfmApp")
sfmApp.GetShots = lambda: [shot]
sfmApp.GetFramesPerSecond = lambda: 30.0
sfmApp.ExecuteGameCommand = lambda c: sfm.__dict__.setdefault("ran", []).append(c)
sfmApp.GetHeadTimeInSeconds = lambda: head["t"]
sfmApp.SetHeadTimeInSeconds = set_head
sfmApp.GetTimelineMode = lambda: 2
for m in (vs, sfm, sfmApp):
    sys.modules[m.__name__] = m

from PySide import QtGui
app = QtGui.QApplication(sys.argv)  # console/screenshot commands use widgets
import sfm_claude_bridge
sfm_claude_bridge.start(port)
sys.__stdout__.write("READY\n")
sys.__stdout__.flush()
app.exec_()
