# SFM helpers for a Python bridge running inside Source Filmmaker (Python 2.7).
# Needs a bridge module available as `bridge` (key, pose, save and screenshot commands).
# The bridge is not part of this repository. Load inside SFM with:
#   execfile(r'C:\path\to\claude_sfm_tools.py')
# Keys are edited, so run edits inside an undo scope (the bridge's default).
#
#   delete_set(name)                      remove a model's animation set (same as right-click Delete)
#   list_sequences(set_name, contains)    preset animations inside a model
#   apply_sequence(set_names, seq, start, stagger, fps)   key a preset animation, one set after another
#                                         (core_arms presets are 24 fps)
#   pose_from_sequence(set_name, seq, frame)         static pose taken from one frame of a preset
#   aim_glados(set_name, camera, seq, frame)         static pose with the eye on a camera
#   add_model(file_name), add_camera(), read_work_camera()
#                                         no clicks; they run on timers, read JOB for the result
#   export_movie(path, start, end, kind, size, samples)   render an AVI or PNG frames; then export_files(path),
#                                         then export_restore()
#   import_camera(camera, json_path, start)          key a tracked camera path (camera_keys.py)
#   set_fov(camera, degrees, time)
# Never open SFM context menus by sending synthetic Qt events: it crashed SFM twice.
import vs, math, gc, json, os
from PySide import QtCore, QtGui

def _shot():
    return sfmApp.GetShotAtCurrentTime()

def _set(name):
    for a in _shot().animationSets:
        if a.GetName() == name:
            return a
    raise ValueError('no animation set called %s' % name)

def refresh():
    t = sfmApp.GetHeadTimeInSeconds()
    for x in (t + 0.5, t):
        sfmApp.SetHeadTimeInSeconds(x)
        bridge._pump(400)

# ---- quaternions [x,y,z,w] ----
def _qm(a, b):
    x1, y1, z1, w1 = a
    x2, y2, z2, w2 = b
    return [w1*x2 + x1*w2 + y1*z2 - z1*y2, w1*y2 - x1*z2 + y1*w2 + z1*x2,
            w1*z2 + x1*y2 - y1*x2 + z1*w2, w1*w2 - x1*x2 - y1*y2 - z1*z2]

def _conj(q):
    return [-q[0], -q[1], -q[2], q[3]]

def _rot(q, v):
    return _qm(_qm(q, [v[0], v[1], v[2], 0.0]), _conj(q))[:3]

def _add(a, b):
    return [a[0]+b[0], a[1]+b[1], a[2]+b[2]]

def _sub(a, b):
    return [a[0]-b[0], a[1]-b[1], a[2]-b[2]]

def _unit(v):
    n = math.sqrt(sum(x*x for x in v))
    return [x/n for x in v]

# ---- model data ----
def _short(bone_name):
    return bone_name.split('(', 1)[1].rsplit(')', 1)[0]

def _parents(gm):
    """bone name -> parent bone name, and the names in the engine's bone order."""
    par = {}
    def walk(d, p):
        for c in d.children:
            n = _short(c.GetTransform().GetName())
            par[n] = p
            walk(c, n)
    walk(gm, None)
    return par, [_short(b.GetName()) for b in gm.bones]

def _sequence_local(gm, seq, frame):
    """bone name -> (position, quaternion) relative to its parent."""
    par, names = _parents(gm)
    world = {}
    mats = vs.Studio_GetSequenceBonesAtFrame(gm.GetModelHandle(), seq, frame)
    for n, m in zip(names, mats):
        p, q = vs.Vector(0, 0, 0), vs.Quaternion(0, 0, 0, 1)
        vs.MatrixPosition(m, p)
        vs.MatrixQuaternion(m, q)
        world[n] = ([p.x, p.y, p.z], [q.x, q.y, q.z, q.w])
    local = {}
    for n in names:
        p, q = world[n]
        if par.get(n):
            pp, pq = world[par[n]]
            local[n] = (_rot(_conj(pq), _sub(p, pp)), _qm(_conj(pq), q))
        else:
            local[n] = (p, q)
    return local

def _world(local, par, n):
    p, q = local[n]
    if not par.get(n):
        return p, q
    pp, pq = _world(local, par, par[n])
    return _add(pp, _rot(pq, p)), _qm(pq, q)

def _layer(log):
    return log.GetLayer(log.GetNumLayers() - 1)

def _value(v):
    return vs.Quaternion(*v) if len(v) == 4 else vs.Vector(*v)

def _set_static(log, v):
    """One constant key. Works on model bones and rootTransform. On a camera it crashed SFM twice:
    use bridge.cmd_remove_keys and bridge.cmd_set_transform there."""
    L = _layer(log)
    for k in range(L.GetKeyCount() - 1, 0, -1):
        L.RemoveKey(k)
    log.InsertKey(vs.DmeTime_t(L.GetKeyTime(0).GetSeconds()), _value(v))

def _write_pose(a, local):
    n = 0
    for c in a.controls:
        if c.GetName() in local:
            p, q = local[c.GetName()]
            _set_static(c.positionChannel.log, p)
            _set_static(c.orientationChannel.log, q)
            n += 1
    return n

def _root(a):
    """Root placement (position, quaternion) from the last key of rootTransform."""
    c = [c for c in a.controls if c.GetName() == 'rootTransform'][0]
    L = _layer(c.positionChannel.log)
    p = L.GetKeyValue(L.GetKeyCount() - 1)
    return c, [p.x, p.y, p.z]

# ---- tools ----
def delete_set(name):
    """Remove a model, light or camera: animation set, scene dag and channels clip."""
    shot = _shot()
    if shot.camera is not None and shot.camera.GetName() == name:
        raise ValueError('%s is the shot camera; switch camera first' % name)
    index = [i for i, x in enumerate(shot.animationSets) if x.GetName() == name]
    dags = []
    def walk(parent):
        for d in list(parent.children):
            if d.GetName() == name:
                dags.append((parent, d))
            else:
                walk(d)
    walk(shot.scene)                       # cameras sit under a "Cameras" dag
    clips = []
    for group in sfmApp.GetTrackGroupsOfClip(shot):
        for track in sfmApp.GetTracksOfTrackGroup(group):
            if track.GetName() == 'animSetEditorChannels':
                clips = [(track, c) for c in sfmApp.GetClipsOfTrack(track) if c.GetName() == name]
    if not index and not dags:
        raise ValueError('nothing called %s' % name)
    if index:
        shot.animationSets.remove(index[0])
    for parent, d in dags:
        parent.RemoveChild(d)
    for track, clip in clips:
        track.RemoveClip(clip)
    refresh()
    return {'sets': len(index), 'dags': len(dags), 'clips': len(clips)}

def list_sequences(set_name, contains=''):
    h = _set(set_name).gameModel.GetModelHandle()
    return [s for s in vs.Studio_GetSequenceList(h) if contains.lower() in s.lower()]

def apply_sequence(set_names, seq, start=1.0, stagger=0.0, fps=24.0):
    shot = _shot()
    written = 0
    for i, name in enumerate(set_names):
        a = _set(name)
        gm = a.gameModel
        h = gm.GetModelHandle()
        # this call returns the last frame number; it gives no usable fps, so fps is passed in
        last = vs.Studio_CalcSequenceFrameCount(h, vs.Studio_FindSequenceIndex(h, seq))
        frames = [_sequence_local(gm, seq, f) for f in range(last + 1)]
        for c in a.controls:
            if c.GetName() not in frames[0]:
                continue
            for idx, channel in ((0, 'positionChannel'), (1, 'orientationChannel')):
                log = getattr(c, channel).log
                L = _layer(log)
                r = L.GetKeyValue(0)                      # rest key, kept
                rest = [r.x, r.y, r.z] + ([r.w] if idx else [])
                values = [fr[c.GetName()][idx] for fr in frames]
                if idx:                                   # keep quaternions on one side
                    previous, fixed = rest, []
                    for q in values:
                        if sum(x*y for x, y in zip(q, previous)) < 0:
                            q = [-x for x in q]
                        fixed.append(q)
                        previous = q
                    values = fixed
                if max(abs(x-y) for v in values for x, y in zip(v, rest)) < 0.01:
                    continue
                for k in range(L.GetKeyCount() - 1, 0, -1):
                    L.RemoveKey(k)
                for f, v in enumerate(values):
                    t = bridge._shot_to_log(shot, name, start + i*stagger + f/fps)
                    log.InsertKey(vs.DmeTime_t(t), _value(v))
                    written += 1
    refresh()
    return written

def pose_from_sequence(set_name, seq, frame):
    a = _set(set_name)
    n = _write_pose(a, _sequence_local(a.gameModel, seq, frame))
    refresh()
    return n

def aim_glados(set_name='glados', camera='camera1', seq='gladosbattle_pre03', frame=80):
    """Pose from one sequence frame, turn the whole body and tilt the head so the eye faces the camera."""
    a = _set(set_name)
    gm = a.gameModel
    par = _parents(gm)[0]
    local = _sequence_local(gm, seq, frame)
    head, eye = 'glados_export_head_tip', 'glados_export_headbits_eye_leftright'
    root_control, origin = _root(a)
    v = _set(camera).camera.GetTransform().GetAttribute('position').GetValue()
    cam = _sub([v.x, v.y, v.z], origin)
    yaw = 0.0
    for i in range(20):
        pos, q = _world(local, par, eye)
        forward = _rot(q, [0.0, -1.0, 0.0])
        world_q = [0.0, 0.0, math.sin(yaw/2), math.cos(yaw/2)]
        d = _sub(cam, _rot(world_q, pos))
        yaw = math.atan2(d[1], d[0]) - math.atan2(forward[1], forward[0])
        world_q = [0.0, 0.0, math.sin(yaw/2), math.cos(yaw/2)]
        d = _unit(_sub(_rot(_conj(world_q), cam), pos))      # camera direction, model space
        cross = [forward[1]*d[2]-forward[2]*d[1], forward[2]*d[0]-forward[0]*d[2],
                 forward[0]*d[1]-forward[1]*d[0]]
        dot = sum(x*y for x, y in zip(forward, d))
        turn = _unit(cross + [1.0 + dot]) if dot > -0.999 else [1.0, 0.0, 0.0, 0.0]
        head_q = _qm(turn, _world(local, par, head)[1])
        parent_q = _world(local, par, par[head])[1]
        local[head] = (local[head][0], _qm(_conj(parent_q), head_q))
    pos, q = _world(local, par, eye)
    world_q = [0.0, 0.0, math.sin(yaw/2), math.cos(yaw/2)]
    forward = _rot(world_q, _rot(q, [0.0, -1.0, 0.0]))
    d = _unit(_sub(cam, _rot(world_q, pos)))
    error = math.degrees(math.acos(min(1.0, sum(x*y for x, y in zip(forward, d)))))
    _write_pose(a, local)
    _set_static(root_control.orientationChannel.log, world_q)
    refresh()
    return {'yaw': round(math.degrees(yaw), 1), 'error_deg': round(error, 3),
            'eye': [round(x, 1) for x in _add(_rot(world_q, pos), origin)]}

# ---- SFM's own menu commands, pressed from a timer ----
# Each step must run from its own timer: SFM's picker only draws and reads keys between requests,
# never inside _pump(). So these return at once; read JOB a few seconds later.
# Use run_python(undo=False) for them, SFM opens its own undo step.
# Search widgets as QtGui.QWidget, never QtCore.QObject.
JOB = {'state': 'idle', 'error': None, 'result': None}
_timers = []
_timers_keep = []

class _Handed(Exception):
    """A step started a new job; the old one stops here."""

def _class(w):
    try:
        return w.metaObject().className()
    except RuntimeError:                   # PySide wrapper of a widget SFM already deleted
        return ''

def _alive(widgets):
    return [w for w in widgets if _class(w)]

def _widget(cls):
    for w in list(sfmApp.GetMainWindow().findChildren(QtGui.QWidget)):
        if _class(w) == cls:
            return w

class _MainWindow(object):
    """SFM hands out its main window as a bare QObject, which breaks the bridge's screenshots."""
    def isVisible(self): return True
    def findChildren(self, kind):
        return _alive(sfmApp.GetMainWindow().findChildren(kind))
    def width(self): return QtGui.QApplication.desktop().width()
    def height(self): return QtGui.QApplication.desktop().height()
    def winId(self): return QtGui.QApplication.desktop().winId()

bridge._main_window = lambda: _MainWindow()

def _steps(name, steps):
    """steps: [(seconds to wait before it, function)]. A step that raises is tried again every
    0.4 s, 15 times (a window may still be loading). The last step's return value is the result."""
    JOB.update(state=name, error=None, result=None)
    del _timers[:]
    def go(i, tries):
        def run():
            try:
                r = steps[i][1]()
            except _Handed:
                return
            except Exception, e:
                if tries < 15:
                    gc.collect()           # drop dead PySide wrappers
                    schedule(i, 0.4, tries + 1)
                else:
                    JOB.update(state='failed', error='step %d: %s: %s' % (i, type(e).__name__, e))
                return
            if i + 1 < len(steps):
                schedule(i + 1, steps[i + 1][0], 0)
            else:
                JOB.update(state='done', result=r)
        return run
    def schedule(i, seconds, tries):
        t = QtCore.QTimer()
        t.setSingleShot(True)
        t.timeout.connect(go(i, tries))
        t.start(int(seconds * 1000))
        _timers.append(t)
    schedule(0, steps[0][0], 0)
    return 'started, read JOB in about %d s' % (sum(x[0] for x in steps) + 1)

def _plus_menu(text):
    editor = _widget('CQAnimationSetEditor')
    for b in editor.findChildren(QtGui.QToolButton):
        if b.toolTip() == 'Add':
            for a in b.menu().actions():
                if a.text().replace('&', '') == text:
                    return a.trigger()
    raise ValueError('no menu item %s' % text)

def menu(*path):
    """Press a main menu item, e.g. menu('File', 'Export', 'Movie...'). Call it from _steps."""
    actions = _alive(sfmApp.GetMainWindow().findChildren(QtGui.QMenuBar))[0].actions()
    for i, text in enumerate(path):
        hit = [a for a in actions if a.text().replace('&', '') == text]
        if not hit:
            raise ValueError('no menu item %s' % text)
        if i == len(path) - 1:
            return hit[0].trigger()
        actions = hit[0].menu().actions()

def _picker():
    for w in QtGui.QApplication.topLevelWidgets():
        if _class(w).endswith('PickerDialog') and isinstance(w, QtGui.QWidget) and w.isVisible():
            return w
    raise ValueError('the model picker did not open')

def _picker_type(text):
    dialog = _picker()                     # keep the parent: its children die with its wrapper
    w = [c for c in dialog.findChildren(QtGui.QWidget)
         if _class(c) == 'CQVGUIInnerPanelWidget'][0]
    w.setFocus()
    for ch in text:
        for kind in (QtCore.QEvent.KeyPress, QtCore.QEvent.KeyRelease):
            QtGui.QApplication.postEvent(w, QtGui.QKeyEvent(kind, ord(ch.upper()),
                                                            QtCore.Qt.NoModifier, ch))

def _picker_press(label):
    dialog = _picker()
    for b in dialog.findChildren(QtGui.QPushButton):
        if b.text().replace('&', '') == label:
            return b.click()

def _set_names():
    return [a.GetName() for a in _shot().animationSets]

def add_model(file_name, wait=2.0):
    """Add a model with no click. file_name: the .mdl name without folder or extension.
    The result lists (new set, model path): check the path, the first match in the list wins.
    The model appears at the camera; place it with bridge.cmd_set_transform.
    After SFM starts, the picker first scans all models and selects nothing until it is done,
    so a first try that adds nothing is repeated once with a 12 s wait (about 25 s in all)."""
    old = set(_set_names())
    def added():
        new = [(n, _set(n).gameModel.GetModelName()) for n in _set_names() if n not in old]
        if not new:
            raise ValueError('no model was added; is %s the right file name?' % file_name)
        return new
    def second_try():
        if [n for n in _set_names() if n not in old] or wait > 10:
            return
        _timers_keep.append(list(_timers))
        add_model(file_name, 12.0)
        raise _Handed('repeating with a longer wait')
    return _steps('add_model', [
        (0.05, lambda: _plus_menu('Create Animation Set for New Model')),
        (wait, lambda: _picker_type(file_name)),
        (3.0, lambda: _picker_press('Open')),
        (1.5, second_try),
        (0.1, added)])

def add_camera():
    """New camera with its animation set, placed where the shot camera is."""
    old = set(_set_names())
    return _steps('add_camera', [
        (0.05, lambda: _plus_menu('Create Animation Set for New Camera')),
        (1.0, lambda: [n for n in _set_names() if n not in old])])

def _viewport_slot(slot):
    return QtCore.QMetaObject.invokeMethod(_widget('CQPrimaryViewportEditor'), slot)

def _camera_button():
    editor = _widget('CQPrimaryViewportEditor')
    for b in editor.findChildren(QtGui.QToolButton):
        if b.toolTip() == 'Camera':
            return b.text()

def read_work_camera():
    """Pose of the Work Camera: SFM's New Camera copies the current view, so make one,
    read it, delete it and put the shot camera back."""
    before = _shot().camera.GetName()
    was_work = _camera_button() == 'Work Camera'
    def read():
        cam = _shot().camera
        name = cam.GetName()
        if name == before:
            raise ValueError('no camera was made')
        t = cam.GetTransform()
        pose = {'position': bridge._vec(t.GetAttribute('position').GetValue()),
                'orientation': bridge._vec(t.GetAttribute('orientation').GetValue()),
                'fov': str(cam.fieldOfView)}
        guard = vs.CUndoScopeGuard('Claude: read work camera')
        try:
            bridge.cmd_set_shot_camera(before)
            delete_set(name)
        finally:
            guard.Release()
        if was_work:
            _viewport_slot('ToggleWorkCamera')
        return pose
    steps = [] if was_work else [(0.05, lambda: _viewport_slot('ToggleWorkCamera'))]
    return _steps('read_work_camera', steps + [
        (1.0, lambda: _viewport_slot('CreateNewCamera')), (1.0, read)])

def _dialog(cls):
    for w in QtGui.QApplication.topLevelWidgets():
        if _class(w) == cls and isinstance(w, QtGui.QWidget) and w.isVisible():
            return w
    raise ValueError('%s is not open' % cls)

def _pick(combo, text):
    i = combo.findText(text)
    if i < 0:
        raise ValueError('no option %s in %s' % (text, [combo.itemText(k) for k in range(combo.count())]))
    combo.setCurrentIndex(i)
    combo.activated[int].emit(i)
    combo.activated[str].emit(text)

def _put(edit, text):
    edit.setText(text)
    edit.textEdited.emit(text)
    edit.editingFinished.emit()

_export_before = {}

def export_restore():
    """SFM remembers the last export settings. Run this after an export to put your own back."""
    old = dict(_export_before)
    def fill():
        d = _dialog('CQMovieLayoffSettingsDialog')
        combos = d.findChildren(QtGui.QComboBox)
        _pick(combos[0], old['kind'])
        _pick(combos[3], old['size'])
        _pick(combos[4], old['span'])
        _put(d.findChildren(QtGui.QLineEdit)[0], old['path'])
        for b in d.findChildren(QtGui.QPushButton):
            if b.text().replace('&', '') == 'Cancel':      # Cancel keeps the values too
                return b.click()
    def run():
        t = QtCore.QTimer()
        t.setSingleShot(True)
        t.timeout.connect(fill)
        t.start(1200)
        _timers.append(t)
        menu('File', 'Export', 'Movie...')
        return old
    return _steps('export_restore', [(0.05, run)])

def export_movie(path, start=None, end=None, kind='Movie', size='720p', samples=None):
    """File > Export > Movie. Saves the session first (SFM insists). path has no extension.
    kind: 'Movie' (AVI) or 'Image Sequence' (PNG). size: 360p, 480p, 720p.
    start/end in seconds, or None for the whole sequence. samples: 8..256, None = camera's own.
    JOB turns 'done' when the render has STARTED; export_files(path) says when it has finished.
    About 4 frames a second at 360p, 8 samples.
    To watch an animation, render an image sequence at 360p and look at the frames."""
    bridge.cmd_save_session()
    problem = []
    def fill():
        d = _dialog('CQMovieLayoffSettingsDialog')
        press = 'Cancel'
        try:
            combos = d.findChildren(QtGui.QComboBox)
            edits = d.findChildren(QtGui.QLineEdit)
            _export_before.update(kind=combos[0].currentText(), size=combos[3].currentText(),
                                  span=combos[4].currentText(), path=edits[0].text())
            _pick(combos[0], kind)
            _pick(combos[3], size)
            if start is not None and end is not None:
                _pick(combos[4], 'Custom')
                _pick(combos[5], 'Seconds')
                _put(edits[3], '%.3f' % start)
                _put(edits[4], '%.3f' % end)
            if samples:
                _pick(combos[6], '%d (override)' % samples)
                _pick(combos[7], '%d (override)' % samples)
            _put(edits[0], path)
            press = 'Export Movie'
        except Exception, e:
            problem.append('%s: %s' % (type(e).__name__, e))
        for b in d.findChildren(QtGui.QPushButton):
            if b.text().replace('&', '') == press:
                return b.click()
    def run():
        t = QtCore.QTimer()
        t.setSingleShot(True)
        t.timeout.connect(fill)
        t.start(1500)
        _timers.append(t)
        menu('File', 'Export', 'Movie...')         # returns when the dialog is closed
        return {'problem': problem, 'next': 'poll export_files(path)'}
    return _steps('export_movie', [(0.05, run)])

def export_files(path):
    """SFM writes <path>_<computer>.txt last, so 'finished' means that log is there."""
    folder, base = os.path.split(path)
    files = sorted(f for f in os.listdir(folder) if f.startswith(base))
    return {'finished': any(f.endswith('.txt') for f in files), 'count': len(files), 'files': files[:5]}

def import_camera(camera, path, start=0.0):
    """Key a camera path from a JSON file made by camera_keys.py:
    {"fov": degrees or null, "keys": [[seconds, [x,y,z], [qx,qy,qz,qw]], ...]}. Replaces its old
    keys. Uses only the bridge's own key functions."""
    data = json.load(open(path))
    bridge.cmd_remove_keys(camera, 'transform', None, None, 'both')
    for t, position, orientation in data['keys']:
        bridge.cmd_set_transform(camera, 'transform', [float(x) for x in position],
                                 [float(x) for x in orientation], start + float(t), False)
    if data.get('fov'):
        set_fov(camera, data['fov'])
    refresh()
    return {'keys': len(data['keys']), 'fov': data.get('fov')}

def set_fov(camera, degrees, time=0.0):
    """Key the horizontal field of view (10 to 120 degrees)."""
    return bridge.cmd_set_control(camera, 'fieldOfView', (float(degrees) - 10.0) / 110.0, time)
