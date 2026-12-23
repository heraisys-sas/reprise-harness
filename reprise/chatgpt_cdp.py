"""Binaire, profil/verrou, sondes CDP, cycle de vie DOM et dispatch ChatGPT Desktop (#658)."""
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import time
import uuid

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claude_cdp_pipe import launch_cdp_process, terminate_chrome
import runtime_paths
from chatgpt_capture import (
    CAPTURE_REREAD_BUDGET_SECONDS,
    CAPTURE_REREAD_INTERVAL_SECONDS,
    COMPLETION_MARKERS,
    COMPLETION_POLL_INTERVAL_SECONDS,
    COMPLETION_TIMEOUT_SECONDS,
    CONVERSATION_CREATED_MARKER,
    CONVERSATION_ID_PATTERN,
    DRAFT_OWNERSHIP_PREFIX_CHARS,
    MAX_CAPTURE_CHARS,
    MAX_PROBE_CODE_UNITS,
    MAX_PROMPT_CHARS,
    MAX_RECEIPT_BYTES,
    MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
    MIN_USEFUL_REPLY_CHARS,
    OBSERVER_SCRIPT,
    REPLY_CHROME_LINES,
    REPLY_FOOTERS,
    REPLY_LABELS,
    REPLY_SENTINEL,
    REQUEST_KEY,
    RESPONSE_EXCERPT_CHARS,
    SEND_HELPERS,
    STREAM_QUIET_MS,
    TURN_COMPLETE_MARKER,
    WINDOW_TITLE,
    _capture_digest,
    _clear_own_draft,
    _evaluate_send,
    _normalize,
    _owned_draft_prefix,
    _send_receipt,
    _squash,
    _usable_reply,
    extract_reply,
    is_prompt_echo,
)

DEFAULT_BINARY = Path('/Applications/ChatGPT.app/Contents/MacOS/ChatGPT')
# Clone gelé à identité propre (contrat APP-CLONES) : préféré pour le profil
# dédié dès qu'il existe.
RECHATGPT_BINARY = Path.home() / 'Applications/ReChatGPT.app/Contents/MacOS/ChatGPT'
DEFAULT_PROFILE_ROOT = Path.home() / 'Library/Application Support/Reprise/chatgpt-cdp-profiles'

def resolve_binary(binary, name):
    """None → le clone ReChatGPT pour le profil dédié, sinon l'app officielle."""
    if binary is not None:
        return Path(binary).expanduser().absolute()
    if name == 'dedicated' and RECHATGPT_BINARY.is_file():
        return RECHATGPT_BINARY
    return DEFAULT_BINARY


def dedicated_binary():
    """Binary launched by the ReChatGPT button: the clone when present."""
    return resolve_binary(None, 'dedicated')


def dedicated_profile(profile_root=DEFAULT_PROFILE_ROOT):
    """Named isolated profile reserved for the dedicated clone."""
    return profile_path(profile_root, 'dedicated')


PROFILE_NAME = re.compile(r'[A-Za-z0-9_-]{1,64}\Z')
MAIN_URL = 'app://-/index.html'
# Fixed, read-only probe. Never capture conversation text or authorization tokens.
DIAG_PROBE = r"""(() => {
  const candidates = [];
  const controls = [...document.querySelectorAll(
    'button, [role="tab"], [role="radiogroup"], [role="radio"], ' +
    '[role="button"], [role="group"], [role="segmentedcontrol"]')];
  for (const e of controls) {
    const r = e.getBoundingClientRect();
    if (r.top < 0 || r.top > 400 || r.bottom < 0) continue;
    const style = getComputedStyle(e);
    if (style.display === 'none' || style.visibility === 'hidden' ||
        r.width <= 0 || r.height <= 0) continue;
    const text = (e.innerText || e.getAttribute('aria-label') || '')
      .replace(/\s+/g, ' ').trim();
    const role = e.getAttribute('role');
    if (!/chatgpt|codex/i.test(text) &&
        !['tab', 'radiogroup', 'radio', 'group', 'segmentedcontrol'].includes(role))
      continue;
    const attrs = {};
    for (const a of [...e.attributes]) {
      if (a.name.startsWith('data-'))
        attrs[a.name.slice(0, 80)] = a.value.slice(0, 120);
    }
    candidates.push({
      tag: e.tagName.toLowerCase(), text: text.slice(0, 80),
      role, aria_selected: e.getAttribute('aria-selected'),
      aria_pressed: e.getAttribute('aria-pressed'),
      aria_checked: e.getAttribute('aria-checked'),
      aria_expanded: e.getAttribute('aria-expanded'),
      data: attrs, class: String(e.className || '').slice(0, 120),
      rect: {x: Math.round(r.x), y: Math.round(r.y),
             w: Math.round(r.width), h: Math.round(r.height)}
    });
    if (candidates.length >= 200) break;
  }
  // #556 : boutons du composer (libellé, data-testid, id), sans texte de
  // conversation, pour prouver le repérage du bouton d'envoi.
  const composer_buttons = [];
  const editors = [...document.querySelectorAll(
    'textarea, [contenteditable="true"], [role="textbox"]')]
    .filter(e => e.getBoundingClientRect().width >= 80);
  const scope = editors.length === 1
    ? (editors[0].closest('form') || editors[0].parentElement?.parentElement?.parentElement)
    : null;
  for (const b of scope ? [...scope.querySelectorAll('button')] : []) {
    const r = b.getBoundingClientRect();
    composer_buttons.push({
      aria_label: (b.getAttribute('aria-label') || '').slice(0, 80),
      title: (b.getAttribute('title') || '').slice(0, 80),
      testid: (b.getAttribute('data-testid') || '').slice(0, 80),
      id: (b.id || '').slice(0, 80), disabled: !!b.disabled,
      visible: r.width > 0 && r.height > 0});
    if (composer_buttons.length >= 20) break;
  }
  // #663 : présence et métadonnées des champs <input type="file"> (jamais de nom ni contenu).
  const all_file_inputs = [...document.querySelectorAll('input[type="file"]')];
  const file_inputs = all_file_inputs.slice(0, 10).map(e => ({
    id: (e.id || '').slice(0, 80),
    name: (e.getAttribute('name') || '').slice(0, 80),
    testid: (e.getAttribute('data-testid') || '').slice(0, 80),
    aria_label: (e.getAttribute('aria-label') || '').slice(0, 80),
    accept: (e.getAttribute('accept') || '').slice(0, 160),
    multiple: !!e.multiple,
    disabled: !!e.disabled,
    in_composer: !!(scope && scope.contains(e)),
    in_form: !!e.closest('form'),
  }));
  return {href: location.href, title: document.title, candidates,
          editor_count: editors.length, composer_buttons,
          file_input_count: all_file_inputs.length, file_inputs};
})()"""

DIAG_MAX_BYTES = 8 * 1024


def _bounded_diag(result):
    """Return a small JSON-safe renderer excerpt, trimming candidates first."""
    if not isinstance(result, dict):
        raise ValueError('invalid_diag')
    diag = {'href': str(result.get('href', ''))[:512],
            'title': str(result.get('title', ''))[:256],
            'candidates': result.get('candidates')
            if isinstance(result.get('candidates'), list) else [],
            'truncated': False}
    # #556 : preuve du repérage du bouton d'envoi (bornée, sans conversation).
    if isinstance(result.get('composer_buttons'), list):
        diag['composer_buttons'] = result['composer_buttons'][:20]
    if isinstance(result.get('editor_count'), int):
        diag['editor_count'] = result['editor_count']
    # #663 : métadonnées bornées des <input type="file"> (aucun nom ni contenu de fichier).
    if isinstance(result.get('file_inputs'), list):
        diag['file_inputs'] = result['file_inputs'][:10]
    if isinstance(result.get('file_input_count'), int) and not isinstance(result.get('file_input_count'), bool):
        diag['file_input_count'] = result['file_input_count']
    while len(json.dumps(diag, ensure_ascii=False,
                         separators=(',', ':')).encode('utf-8')) > DIAG_MAX_BYTES:
        if diag['candidates']:
            diag['candidates'].pop()
            diag['truncated'] = True
        else:
            diag['href'] = diag['href'][:128]
            diag['title'] = diag['title'][:64]
            diag['truncated'] = True
            if len(json.dumps(diag, ensure_ascii=False,
                              separators=(',', ':')).encode('utf-8')) <= DIAG_MAX_BYTES:
                break
            raise ValueError('diag_too_large')
    return diag





RENDERER_PROBE = """(() => ({
    href: location.href,
    ready: document.readyState,
    composer_count: [...document.querySelectorAll('textarea, [contenteditable="true"], [role="textbox"]')]
      .filter(e => { const r=e.getBoundingClientRect();
                    return r.width >= 80 && r.height >= 12 && !e.disabled && !e.readOnly; }).length
}))()"""

# Read-only probe of the top-left mode selector trigger (Radix menu trigger,
# per live diag evidence: text "Codex", aria-expanded, data-state). Never a
# toggle: switching requires trigger click + menu item click + re-read.
MODE_PROBE = r"""(() => { /* __reprise_mode_probe */
  const candidates = [];
  const controls = [...document.querySelectorAll(
    'button, [role="button"], [role="tab"], [role="radio"]')];
  for (const e of controls) {
    const r = e.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) continue;
    const style = getComputedStyle(e);
    if (style.display === 'none' || style.visibility === 'hidden') continue;
    const text = (e.innerText || e.getAttribute('aria-label') || '')
      .replace(/\s+/g, ' ').trim();
    const label = text.toLowerCase();
    if (label !== 'chatgpt' && label !== 'codex') continue;
    candidates.push({
      tag: e.tagName.toLowerCase(), text: text.slice(0, 80),
      aria_expanded: e.getAttribute('aria-expanded'),
      data_state: e.getAttribute('data-state'),
      rect: {x: Math.round(r.x), y: Math.round(r.y),
             w: Math.round(r.width), h: Math.round(r.height)}
    });
    if (candidates.length >= 20) break;
  }
  return {state: candidates.length ? candidates[0].text : null, candidates};
})()"""

# Realistic pointer sequence for the mode clicks: the Radix menu opens on
# pointerdown, and a plain el.click() dispatches no pointer events — the
# trigger reported "clicked" yet the menu stayed closed (live receipt #248,
# dispatch chatgpt-mode-248-live-a2). Coordinates sit at the element center,
# with an el.click() fallback when PointerEvent is unavailable.
_POINTER_FIRE = r"""  const r = target.getBoundingClientRect();
  const base = {bubbles: true, cancelable: true, composed: true,
                clientX: r.x + r.width / 2, clientY: r.y + r.height / 2,
                button: 0};
  if (typeof PointerEvent === 'function') {
    const pointer = {...base, pointerId: 1, isPrimary: true,
                     pointerType: 'mouse'};
    target.dispatchEvent(new PointerEvent('pointerdown', pointer));
    target.dispatchEvent(new MouseEvent('mousedown', base));
    target.dispatchEvent(new PointerEvent('pointerup', pointer));
    target.dispatchEvent(new MouseEvent('mouseup', base));
    target.dispatchEvent(new MouseEvent('click', base));
  } else {
    target.click();
  }
"""

# Bounded click sequence for the mode switch, evaluated (never CDP input
# methods): click the trigger, wait (bounded poll) for the Radix menu to
# open, then pick the menu item containing ChatGPT. Page-wide surfaces
# (probe, trigger) match the EXACT mode label: a sidebar chip like "Trouver
# une skill UX/UI pour Codex" (live receipt, #248) must never count as a
# candidate or a click target. The menu item stays on the substring match:
# it is role-scoped (menuitem/option) and the mandatory re-read verifies
# the outcome either way.
MODE_TRIGGER_CLICK = (r"""(() => { /* __reprise_mode_trigger */
  const triggers = [...document.querySelectorAll('button, [role="button"]')]
    .filter(e => {
      const text = (e.innerText || e.getAttribute('aria-label') || '')
        .replace(/\s+/g, ' ').trim().toLowerCase();
      return text === 'codex';
    });
  if (triggers.length !== 1) return {clicked: false, reason: 'trigger_not_unique'};
  const target = triggers[0];
""" + _POINTER_FIRE + r"""  return {clicked: true};
})()""")

MODE_ITEM_CLICK = (r"""(() => { /* __reprise_mode_item */
  const items = [...document.querySelectorAll('[role="menuitem"], [role="option"]')]
    .filter(e => /chatgpt/i.test((e.innerText || '').replace(/\s+/g, ' ').trim()));
  if (items.length !== 1) return {clicked: false, reason: 'item_not_unique'};
  const target = items[0];
""" + _POINTER_FIRE + r"""  return {clicked: true};
})()""")

# Bounded poll after the trigger click: the Radix menu renders in a popper
# wrapper and its items may mount a tick after pointerdown. open=false with
# a bounded popper sample feeds the menu_not_opened refusal diag.
MODE_MENU_PROBE = r"""(() => { /* __reprise_mode_menu */
  const items = [...document.querySelectorAll(
    '[role="menuitem"], [role="option"], '
    + '[data-radix-popper-content-wrapper] [role="menuitem"], '
    + '[data-radix-popper-content-wrapper] [role="option"]')];
  const wrapper = document.querySelector('[data-radix-popper-content-wrapper]');
  const sample = {
    items: items.length,
    popper_present: !!wrapper,
    popper_text: wrapper
      ? wrapper.textContent.replace(/\s+/g, ' ').trim().slice(0, 300) : null
  };
  return {open: items.length > 0, sample};
})()"""

MENU_OPEN_TIMEOUT_S = 0.45
MENU_POLL_INTERVAL_S = 0.1


def ensure_chatgpt_mode(transport):
    """Verify (or switch to) pure ChatGPT mode before any irreversible send.

    Reuses the diag conventions: read the trigger state, click through the
    Radix menu when Codex is active (bounded poll for the menu to open),
    then RE-READ; only a positive re-read authorizes the send. Any doubt is
    a refusal carrying bounded candidates.
    """
    def read():
        result = transport.evaluate(MODE_PROBE)
        if not isinstance(result, dict):
            raise ValueError('invalid_mode_probe')
        return result

    def refusal(reason, extra=None):
        try:
            diag = _bounded_diag(read())
            if extra:
                diag.update(extra)
        except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
            diag = None
        return {'verified': False, 'reason': reason, 'diag': diag}

    def menu_poll():
        """Wait (bounded) for the Radix menu to open after the trigger click."""
        deadline = time.monotonic() + MENU_OPEN_TIMEOUT_S
        while True:
            result = transport.evaluate(MODE_MENU_PROBE)
            if isinstance(result, dict) and result.get('open'):
                return result
            if time.monotonic() >= deadline:
                return result if isinstance(result, dict) else None
            time.sleep(MENU_POLL_INTERVAL_S)

    def classify(result):
        """Trust the probe's already-filtered candidate list; fail closed."""
        candidates = result.get('candidates')
        if not isinstance(candidates, list) or not candidates:
            return None, 'selector_missing', None
        # Defense in depth (#248 live evidence): decide only on candidates
        # whose text IS the mode label, so a substring mention ("Trouver une
        # skill UX/UI pour Codex") can never create a false ambiguity. With
        # no exact label, keep the raw list so the fail-closed reasons below
        # (missing/ambiguous/unknown) stay meaningful.
        exact = [entry for entry in candidates
                 if isinstance(entry, dict) and
                 str(entry.get('text', '')).strip().lower()
                 in ('chatgpt', 'codex')]
        if exact:
            candidates = exact
        if len(candidates) > 1:
            return None, 'selector_ambiguous', None
        entry = candidates[0]
        text = str(entry.get('text', '')).strip() if isinstance(entry, dict) else ''
        label = text.lower()
        if label == 'chatgpt':
            return 'ChatGPT', None, text
        if label == 'codex':
            return 'Codex', None, text
        return None, 'unknown_state', text

    try:
        first = read()
        mode_name, problem, _text = classify(first)
        if problem:
            return refusal(problem)
        if mode_name == 'ChatGPT':
            return {'verified': True, 'mode': 'ChatGPT'}
        trigger = transport.evaluate(MODE_TRIGGER_CLICK)
        if not isinstance(trigger, dict) or not trigger.get('clicked'):
            return refusal('click_no_change')
        # Live dispatch lesson (#248, chatgpt-mode-248-live-a2): a synthetic
        # click does not open the Radix menu; after the pointer-sequence
        # trigger click, poll briefly for the menu items before picking one.
        menu = menu_poll()
        if not isinstance(menu, dict) or not menu.get('open'):
            return refusal('menu_not_opened',
                           {'menu': menu.get('sample')
                            if isinstance(menu, dict) else None})
        item = transport.evaluate(MODE_ITEM_CLICK)
        if not isinstance(item, dict) or not item.get('clicked'):
            return refusal('click_no_change')
        second = read()
        mode_name, problem, _text = classify(second)
        if mode_name == 'ChatGPT':
            return {'verified': True, 'mode': 'ChatGPT'}
        if problem in ('selector_missing', 'unknown_state'):
            return refusal('click_no_change')
        return refusal(problem or 'click_no_change')
    except (TimeoutError, EOFError, RuntimeError, OSError, ValueError) as exc:
        try:
            diag = _bounded_diag(read())
        except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
            diag = None
        return {'verified': False, 'reason': 'cdp_error',
                'detail': type(exc).__name__, 'diag': diag}


def profile_path(root, name):
    """Resolve a named isolated profile without following existing symlinks."""
    if not isinstance(name, str) or not PROFILE_NAME.fullmatch(name):
        raise ValueError('Nom de profil CDP invalide.')
    root = Path(root).expanduser().absolute()
    if root.is_symlink() or (root / name).is_symlink():
        raise ValueError('Profil ou racine symbolique refusé.')
    return root / name


def _private_directory(path):
    path = Path(path)
    if path.is_symlink():
        raise ValueError('Dossier symbolique refusé.')
    if not path.exists():
        path.mkdir(mode=0o700, parents=True, exist_ok=False)
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or (stat.S_IMODE(info.st_mode) & 0o077):
        raise ValueError('Dossier de profil non privé ou non détenu par cet utilisateur.')


def _claim_lock(root, name):
    """Never adopt another process or auto-remove a potentially stale lock."""
    lock = root / ('.' + name + '.cdp-pipe.lock')
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, 'O_NOFOLLOW'):
        flags |= os.O_NOFOLLOW
    fd = os.open(lock, flags, 0o600)
    return lock, fd


def _release_lock(lock, fd):
    try:
        owned_inode = os.fstat(fd).st_ino
    except OSError:
        owned_inode = None
    try:
        os.close(fd)
    except OSError:
        pass
    if owned_inode is not None:
        try:
            if lock.lstat().st_ino == owned_inode and not lock.is_symlink():
                lock.unlink()
        except FileNotFoundError:
            pass


def build_args(profile):
    return ['--remote-debugging-pipe', f'--user-data-dir={profile}',
            '--no-first-run']


def select_main(targets):
    """Require exactly one main renderer; do not fall back to arbitrary pages."""
    if not isinstance(targets, (list, tuple)):
        raise ValueError('Inventaire CDP invalide.')
    matches = [item for item in targets if isinstance(item, dict) and
               item.get('type') == 'page' and item.get('url') == MAIN_URL]
    if len(matches) != 1:
        return None, 'target_missing' if not matches else 'target_ambiguous'
    ident = matches[0].get('targetId')
    if not isinstance(ident, str) or not ident:
        return None, 'target_unidentified'
    return ident, 'ready'


def census(transport):
    """Attach to the main app renderer and inspect DOM *without* reading chat."""
    info = transport.call('Target.getTargets', {}).get('targetInfos')
    ident, stage = select_main(info)
    if stage != 'ready':
        return {'status': stage, 'transport': 'cdp-pipe', 'ready': False}
    transport.attach_to(ident)
    result = transport.evaluate(RENDERER_PROBE)
    if not isinstance(result, dict) or result.get('href') != MAIN_URL:
        return {'status': 'target_changed', 'transport': 'cdp-pipe', 'ready': False}
    count = result.get('composer_count')
    ready = type(count) is int and count == 1
    return {'status': 'ready' if ready else 'selectors_stale',
            'transport': 'cdp-pipe', 'ready': ready,
            'composer_count': count if type(count) is int else None,
            'document_ready': result.get('ready')}


def inspect(binary=None, profile_root=DEFAULT_PROFILE_ROOT, name='default'):
    profile = profile_path(profile_root, name)
    binary = resolve_binary(binary, name)
    lock = profile.parent / ('.' + name + '.cdp-pipe.lock')
    return {'status': 'inspect_only', 'transport': 'cdp-pipe',
            'binary_present': binary.is_file() and os.access(binary, os.X_OK),
            'profile_present': profile.is_dir() and not profile.is_symlink(),
            'profile_lock_present': lock.exists() or lock.is_symlink(),
            'launch_attempted': False, 'operator_app_touched': False}


def probe(binary=None, profile_root=DEFAULT_PROFILE_ROOT, name='default'):
    """Launch and stop our own child, never adopt or signal the operator app.

    A second-instance event in Electron could still affect the operator UI;
    this cannot be established from the process launch alone. Coexistence must
    be validated on a real Mac before claiming operator isolation.
    """
    profile = profile_path(profile_root, name)
    binary = resolve_binary(binary, name)
    if binary.is_symlink() or not binary.is_file() or not os.access(binary, os.X_OK):
        return {'status': 'binary_unavailable', 'ready': False, 'launch_attempted': False}
    _private_directory(profile.parent)
    _private_directory(profile)
    lock, fd = _claim_lock(profile.parent, name)
    transport = proc = None
    try:
        try:
            transport, proc = launch_cdp_process(binary, build_args(profile), label='ChatGPT Desktop')
        except (OSError, RuntimeError) as exc:
            return {'status': 'launch_failed', 'ready': False,
                    'launch_attempted': True, 'operator_isolation_verified': False,
                    'reason': type(exc).__name__}
        os.write(fd, str(proc.pid).encode('ascii'))
        os.fsync(fd)
        try:
            # The dedicated Electron renderer is not necessarily present at
            # the first Target.getTargets: poll only the missing-target state.
            outcome = {'status': 'target_missing', 'ready': False}
            for attempt in range(20):
                if proc.poll() is not None:
                    outcome = {'status': 'instance_exited', 'ready': False}
                    break
                outcome = census(transport)
                if outcome['status'] != 'target_missing':
                    break
                if attempt != 19:
                    time.sleep(0.25)
            return outcome | {'launch_attempted': True,
                              'operator_isolation_verified': False}
        except (TimeoutError, EOFError, RuntimeError, OSError, ValueError) as exc:
            return {'status': 'pipe_unavailable', 'ready': False,
                    'launch_attempted': True, 'operator_isolation_verified': False,
                    'reason': type(exc).__name__}
    finally:
        if proc is not None:
            # Never enumerate, quit, signal or adopt the operator's app.
            terminate_chrome(proc, timeout=3)
        if transport is not None:
            for handle in (transport._reader, transport._writer):
                try:
                    handle.close()
                except OSError:
                    pass
        _release_lock(lock, fd)

def _net_enable(transport):
    """Enable the Network domain on the attached renderer; best effort."""
    try:
        transport.call('Network.enable', {'maxTotalBufferSize': 10000000,
                                          'maxResourceBufferSize': 5000000})
        return True
    except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
        return False


def _note_conversation(receipt, conversation_id, divergent=False):
    """Record the observed conversation id in the receipt (best effort).

    A first id is kept; a later divergent id (same pass or a later drain) is
    reported, never fatal and never a refusal — continuation semantics stay
    « fenêtre courante »."""
    if receipt.get('conversation_id') is not None and divergent:
        receipt['conversation_id_divergent'] = True
    if conversation_id is None:
        return
    if receipt.get('conversation_id') is None:
        receipt['conversation_id'] = conversation_id
    elif receipt['conversation_id'] != conversation_id:
        receipt['conversation_id_divergent'] = True


def drain_lifecycle(transport):
    """Combined lifecycle drain (issue #260): the turn-complete marker plus
    the conversation id announced by conversation-created frames.

    Same buffer, same scan pass — a separate drain would split frames
    between the two consumers. The id extraction is bounded to the first
    64 KiB of each payload and never raises on malformed frames. The third
    element reports a second distinct conversation id observed in the pass
    (divergence is recorded in the receipt, never a refusal).
    """
    completed = False
    conversation_id = None
    divergent = False
    for frame in transport.drain_notifications():
        if not isinstance(frame, dict):
            continue
        response = (frame.get('params') or {}).get('response') or {}
        payload = response.get('payloadData') if isinstance(response, dict) else None
        if not isinstance(payload, str):
            continue
        if TURN_COMPLETE_MARKER in payload:
            completed = True
        if CONVERSATION_CREATED_MARKER in payload:
            match = CONVERSATION_ID_PATTERN.search(payload[:65536])
            if not match:
                continue
            found = match.group(1)
            if conversation_id is None:
                conversation_id = found
            elif conversation_id != found:
                divergent = True
    return completed, conversation_id, divergent


def drain_turn_completion(transport):
    """Scan buffered CDP notifications for the turn lifecycle event.

    Returns True once a conversation-turn-complete frame is observed. The
    shared topics socket may predate the Network.enable call: frames keep
    flowing to a session that enables the domain mid-flight (measured).
    """
    return drain_lifecycle(transport)[0]


def apply_window_title(transport):
    """Mark the dedicated window so the operator never confuses the two apps."""
    try:
        return transport.evaluate('document.title = ' + json.dumps(WINDOW_TITLE)) == WINDOW_TITLE
    except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
        return False


def install_stream_observer(transport):
    """Arm the targeted change detector on the attached renderer; best effort."""
    try:
        return transport.evaluate(OBSERVER_SCRIPT) in ('armed', 'already')
    except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
        return False



def _receipt_path(profile, request_key):
    return profile / ('.send-' + hashlib.sha256(request_key.encode('utf-8')).hexdigest() + '.json')


def _load_receipt(path, prompt_hash):
    if not path.exists() and not path.is_symlink():
        return None
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, 'rb') as stored:
        info = os.fstat(stored.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_RECEIPT_BYTES:
            raise ValueError('Invalid receipt type or size')
        data = json.loads(stored.read(MAX_RECEIPT_BYTES + 1))
    if not isinstance(data, dict) or data.get('prompt_sha256') != prompt_hash:
        raise ValueError('Request key belongs to another prompt or malformed receipt')
    return data


def _persist_receipt(path, receipt, *, initial=False):
    # Tune (26 nov. 2026): the durable receipt now carries the captured reply
    # text (bounded by MAX_CAPTURE_CHARS) so a captured_incomplete receipt
    # can be reconciled later without re-reading the conversation. The
    # excerpt, the sha256 and every completion gate field are unchanged.
    durable = dict(receipt)
    if isinstance(durable.get('response_text'), str):
        durable['response_text'] = durable['response_text'][:MAX_CAPTURE_CHARS]
    payload = json.dumps(durable, sort_keys=True, ensure_ascii=False).encode('utf-8')
    if initial:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(path, flags, 0o600)
        target = path
    else:
        target = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(target, flags, 0o600)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if not initial:
            os.replace(target, path)
        # A crash after reservation must not permit a second click after restart.
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if not initial:
            target.unlink(missing_ok=True)


def _bundle_path(binary):
    """The .app bundle owning this binary, for path-accurate activation."""
    for parent in Path(binary).resolve().parents:
        if parent.suffix == '.app':
            return parent
    return None


def _dispatch_enter(transport):
    """Submit the staged prompt with the PoC-validated Enter (keyCode 13).

    Measured live (17/11): the button click can hit a node replaced by the
    thinking-spinner re-render and silently no-op; the Enter key event on the
    focused composer dispatches the whole staged draft.
    """
    transport.call('Input.dispatchKeyEvent',
                   {'type': 'rawKeyDown', 'windowsVirtualKeyCode': 13, 'code': 'Enter',
                    'key': 'Enter', 'text': '\r', 'unmodifiedText': '\r',
                    'nativeVirtualKeyCode': 13})
    transport.call('Input.dispatchKeyEvent',
                   {'type': 'keyUp', 'windowsVirtualKeyCode': 13, 'code': 'Enter',
                    'key': 'Enter'})
    return True


COMPOSER_SETTLE_S = 5.0
COMPOSER_SETTLE_POLL_S = 0.5


def _settled_composer_status(transport, timeout_s=None, poll_s=None):
    """#499 : lecture seule de composerStatus, relue tant que le DOM n'est pas
    stable (selectors_stale juste après un chargement ou une relance).

    Rien n'est écrit ni envoyé ici ; les autres états (draft_conflict,
    target_changed) sont rendus tout de suite, sans attente.
    """
    timeout_s = COMPOSER_SETTLE_S if timeout_s is None else timeout_s
    poll_s = COMPOSER_SETTLE_POLL_S if poll_s is None else poll_s
    deadline = time.monotonic() + timeout_s
    while True:
        status = _evaluate_send(transport, 'composerStatus', None)
        stale = not isinstance(status, dict) or status.get('status') == 'selectors_stale'
        if not stale or time.monotonic() >= deadline:
            return status
        time.sleep(poll_s)


def _dispatch(transport, prompt, profile, request_key, receipt):
    apply_window_title(transport)
    before = _settled_composer_status(transport)
    if not isinstance(before, dict) or before.get('status') != 'ready':
        receipt['reason'] = before.get('status', 'selectors_stale') if isinstance(before, dict) else 'selectors_stale'
        if isinstance(before, dict):
            for key in ('composer_count', 'send_button_count', 'draft_text'):
                if key in before:
                    receipt[key] = before[key]
        return receipt
    # Refusals above stay CDP-quiet: nothing is enabled or injected before a
    # viable dispatch. From here on: Network domain (lifecycle frames flow even
    # if the topics socket predates the enable), then the targeted change
    # detector, then staging and the guarded click.
    _net_enable(transport)
    install_stream_observer(transport)
    if _evaluate_send(transport, 'focusUniqueComposer') is not True:
        receipt['reason'] = 'focus_failed'
        return receipt
    # Select-all first: a leftover draft (crashed prior dispatch) must be
    # REPLACED, not appended to. The owned dedicated profile makes this safe.
    if _evaluate_send(transport, 'selectComposerContent') is not True:
        receipt['reason'] = 'select_failed'
        return receipt
    transport.insert_text(prompt)
    staged = None
    ready_streak = 0
    for attempt in range(15):
        staged = _evaluate_send(transport, 'composerStatus', prompt)
        if isinstance(staged, dict) and staged.get('status') == 'ready':
            # ProseMirror commits the multi-paragraph insert asynchronously:
            # require the staged state twice before the irreversible click.
            ready_streak += 1
            if ready_streak >= 2:
                break
            if attempt != 14:
                time.sleep(0.2)
            continue
        if not isinstance(staged, dict) or staged.get('status') not in ('send_disabled', 'draft_mismatch'):
            break
        ready_streak = 0
        if attempt != 14:
            time.sleep(0.15)
    if not isinstance(staged, dict) or staged.get('status') != 'ready':
        receipt['reason'] = staged.get('status', 'selectors_stale') if isinstance(staged, dict) else 'selectors_stale'
        if isinstance(staged, dict) and 'staged_text' in staged:
            receipt['staged_text'] = staged['staged_text']
        # Issue #308: a draft left behind blocked every later request in
        # draft_conflict. Still before the irreversible marker: erase it
        # only when it is provably the text this holder just inserted.
        _clear_own_draft(transport, prompt, staged, receipt)
        return receipt
    time.sleep(0.5)

    # Irreversible boundary: write an fsync'd uncertainty marker BEFORE click.
    # Even a crash between this marker and the CDP reply must never re-dispatch.
    path = _receipt_path(profile, request_key)
    receipt.update(status='incertain', attempted=True,
                   prompt_sha256=hashlib.sha256(prompt.encode('utf-8')).hexdigest())
    _persist_receipt(path, receipt, initial=True)
    work_interstitial_dismissed = 0
    work_interstitial_label = None
    try:
        # Irreversible boundary already marked. Primary dispatch = the PoC-
        # validated Enter on the focused composer; the send button click is
        # the fallback (its node can be replaced mid-render, measured live).
        receipt['dispatch_action'] = 'enter'
        try:
            _dispatch_enter(transport)
            receipt['click_observed'] = True
        except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
            click = _evaluate_send(transport, 'clickUniqueSend', prompt)
            if not isinstance(click, dict) or click.get('clicked') is not True:
                # Irreversible boundary already crossed at _persist_receipt(initial=True):
                # keep status='incertain' and attempted=True so at-most-once is never broken.
                receipt.update(
                    status='incertain',
                    attempted=True,
                    reason=click.get('status', 'click_unconfirmed') if isinstance(click, dict) else 'click_unconfirmed',
                )
                return receipt
            receipt['click_observed'] = True
            receipt['dispatch_action'] = 'button'
        # Post-send observation (issue #226): completion evidence from two
        # identical rendered polls, the ws.chatgpt.com lifecycle event, and
        # the injected MutationObserver quiet window; reply text anchored on
        # the prompt echo, or on the assistant message containers when the
        # probe exposes them (issue #228). Bounded; never a fatal error.
        best = None
        previous = None
        stable_streak = 0
        completed = quiet = sentinel_seen = dom_marker = False
        chrome_seen = False
        anchor_lost = False
        deadline = time.monotonic() + COMPLETION_TIMEOUT_SECONDS
        completed_at = None
        reread_exhausted = False
        capture_reread_passes = 0
        polls = 0
        last = best = None
        last_source = best_source = last_selector = best_selector = None
        while True:
            turn, conversation, divergent = drain_lifecycle(transport)
            if turn:
                completed = True
                if completed_at is None:
                    completed_at = time.monotonic()
            _note_conversation(receipt, conversation, divergent)
            probe = transport.evaluate(
                '(() => {\n' + SEND_HELPERS + '\nreturn bodyProbe();\n})()')
            if isinstance(probe, dict) and probe.get('work_interstitial_dismissed') is True:
                work_interstitial_dismissed += 1
                label = probe.get('work_interstitial_label')
                if work_interstitial_label is None and isinstance(label, str) and label.strip():
                    work_interstitial_label = label.strip()
            assistant_text = (probe.get('assistant_text')
                              if isinstance(probe, dict) else None)
            if last is not None:
                # Anchoring must survive across polls. Two sources: the
                # assistant containers (issue #228, DOM-anchored) or the
                # body prompt echo (legacy path). Losing both is a real
                # anchor loss; the assistant path merely falling back to
                # the body path is not.
                body_text = probe.get('text') if isinstance(probe, dict) else None
                body_anchored = (isinstance(body_text, str) and
                                 _normalize(prompt) in _normalize(body_text))
                if not (isinstance(assistant_text, str) and assistant_text) \
                        and not body_anchored:
                    anchor_lost = True
                    break
            if isinstance(assistant_text, str) and assistant_text:
                text = assistant_text
                read_source = 'assistant_text'
                read_selector = (probe.get('assistant_selector')
                                 if isinstance(probe, dict) else None)
            else:
                text = probe.get('text') if isinstance(probe, dict) else None
                read_source = 'body_text'
                read_selector = None
            polls += 1
            if isinstance(text, str) and text:
                chrome_seen = chrome_seen or probe.get('chrome_seen') is True
                # Body text stays on the anchor-free path on purpose: the
                # sentinel segment starts after the echo's own sentinel, so a
                # missing echo there is expected. The echo case is caught by
                # the anchor-independent gate of _usable_reply (issue #280).
                reply, anchor, reply_total = extract_reply(
                    None, prompt, assistant_text=text) if isinstance(text, str) else (None, 'prompt_echo_missing', 0)
                if reply is not None:
                    # The conversation is append-only: the LAST extraction is
                    # the current final state; the longest seen is the fallback
                    # (junk like the thinking indicator can outsize a short
                    # true reply, so longest is never preferred over last).
                    last = (reply, anchor, reply_total)
                    last_source, last_selector = read_source, read_selector
                if reply is not None and (best is None or len(reply) > len(best[0])):
                    best = (reply, anchor, reply_total)
                    best_source, best_selector = read_source, read_selector
                evidence = reply if reply is not None else text
                digest = _capture_digest(evidence)
                stable_streak = stable_streak + 1 if previous == digest else 0
                previous = digest
                quiet_ms = probe.get('quiet_ms') if isinstance(probe, dict) else None
                if type(quiet_ms) in (int, float) and quiet_ms >= STREAM_QUIET_MS:
                    quiet = True
            if last is not None and any(marker in text.lower() for marker in COMPLETION_MARKERS):
                dom_marker = True
                break
            if quiet and last is not None:
                break
            if completed and last is not None:
                # Issue #228: bounded DOM re-read instead of a blind 6 s
                # settle. Re-read ONLY (never re-submit) within
                # CAPTURE_REREAD_BUDGET_SECONDS, spaced by
                # CAPTURE_REREAD_INTERVAL_SECONDS; stop once two successive
                # reads are identical AND the read passes _usable_reply.
                # Issue #342: if the reply already carries the explicit
                # REPRISE-CAPTURE-FIN sentinel without truncation and passes
                # _usable_reply, turn-complete + sentinel is sufficient proof
                # without waiting for a second identical read.
                capture_truncated_now = anchor_lost or last[2] > len(last[0])
                sentinel_confirmed = not capture_truncated_now and last[1] == 'sentinel'
                if _usable_reply(last[0], last[1], prompt)[0] and (stable_streak >= 2 or sentinel_confirmed):
                    if stable_streak >= 2:
                        capture_reread_passes = max(1, stable_streak - 1)
                    break
                if time.monotonic() - completed_at >= CAPTURE_REREAD_BUDGET_SECONDS:
                    reread_exhausted = True
                    break
            if time.monotonic() >= deadline:
                break
            time.sleep(CAPTURE_REREAD_INTERVAL_SECONDS if completed
                       else COMPLETION_POLL_INTERVAL_SECONDS)
        turn, conversation, divergent = drain_lifecycle(transport)
        if turn:
            completed = True
        _note_conversation(receipt, conversation, divergent)
        status = _evaluate_send(transport, 'composerStatus', None)
        receipt['composer_emptied'] = isinstance(status, dict) and status.get('status') == 'ready'
        chosen = last if last is not None else best
        chosen_source = last_source if last is not None else best_source
        chosen_selector = last_selector if last is not None else best_selector
        usable, unusable_reason = _usable_reply(chosen[0] if chosen else None,
                                                chosen[1] if chosen else None,
                                                prompt)
        chrome_only = chosen is None and chrome_seen
        if chosen is not None:
            reply, anchor, reply_total = chosen
            # The prompt echo in the rendered conversation is the delivery
            # evidence: the message is visibly part of the client conversation.
            # The sentinel anchor (the reply was cut at REPRISE-CAPTURE-FIN),
            # the ws lifecycle event, the rendered completion marker and the
            # mutation-quiet window are the only completeness evidence.
            sentinel_seen = anchor == 'sentinel'
            receipt['user_confirmed'] = True
            receipt['response_observed'] = True
            # Issue #236: declare capture completeness on the receipt instead
            # of silently clipping. A reply whose detected length exceeded the
            # defensive ceiling (probe window bound) is an amputated capture:
            # it never validates a receipt and is flagged for reconciliation.
            capture_truncated = anchor_lost or reply_total > len(reply)
            if capture_truncated:
                # A truncated capture is never a complete reply, whatever the
                # completion evidence: the delegated result must be reviewed,
                # not consumed as the answer.
                usable = False
                unusable_reason = 'capture_anchor_lost' if anchor_lost else 'capture_truncated'
            elif reread_exhausted and usable:
                # Issue #228: the re-read budget ended without two identical
                # usable reads; a usable-but-unstable capture never confirms.
                # Secondary to the truncation diagnosis above and to any
                # specific reason returned by _usable_reply.
                usable = False
                unusable_reason = 'capture_reread_budget_exhausted'
            # Issue #228 criterion 2/5: chrome or a too-short capture is never
            # a complete reply, and turn_completed: false (a1: no ws event, no
            # sentinel, no DOM marker, DOM silent) never yields
            # response_complete: true even when some text was read.
            completion_evidence = bool(completed or quiet or sentinel_seen
                                       or dom_marker)
            receipt['response_complete'] = bool(completion_evidence and usable)
            if reread_exhausted:
                # Issue #228: bounded re-read ended without a stable usable
                # read; keep the diagnosis on the receipt (status is handled
                # below through the unusable/complete gates, never confirmed).
                receipt['capture_reread_exhausted'] = True
                receipt['capture_reread_budget_seconds'] = CAPTURE_REREAD_BUDGET_SECONDS
            # Issue #228: which DOM source produced the retained capture —
            # the assistant containers when the probe exposed them, else the
            # body text anchored on the prompt echo. Budget exhaustion is
            # signaled by capture_reread_exhausted, not by a source label.
            receipt['capture_source'] = chosen_source
            if chosen_selector:
                receipt['assistant_selector'] = chosen_selector
            receipt['capture_reread_passes'] = capture_reread_passes
            receipt['response_source'] = 'rendered-conversation'
            receipt['response_anchor'] = anchor
            receipt['completion'] = ('sentinel' if sentinel_seen else
                                     'turn-complete' if completed else
                                     'dom-marker' if dom_marker else
                                     'quiet' if quiet else 'timeout')
            receipt['turn_completed'] = completed
            if capture_truncated:
                receipt['output_truncated'] = True
                receipt['output_complete'] = False
                if anchor_lost:
                    receipt['capture_anchor_lost'] = True
                else:
                    receipt['response_full_length'] = reply_total
                receipt['capture_limit_characters'] = MAX_CAPTURE_CHARS
            elif sentinel_seen:
                # Producer-attested completeness: the delegate emitted the
                # exact end marker, so the captured content is the whole
                # answer regardless of its length.
                receipt['output_complete'] = True
            # Raw excerpt/hash are kept unchanged for diagnosis (criterion 3),
            # even when the capture is chrome and the receipt stays incomplete.
            receipt['response_sha256'] = hashlib.sha256(reply.encode('utf-8')).hexdigest()
            receipt['response_chars'] = len(reply)
            receipt['response_excerpt'] = reply[:RESPONSE_EXCERPT_CHARS]
            receipt['response_text'] = reply
        else:
            receipt['completion'] = ('turn-complete' if completed else
                                     'quiet' if quiet else 'timeout')
        if chosen is not None and not usable:
            # Issue #228 criterion 3/4: new durable status. The raw excerpt is
            # kept for diagnosis and the receipt is persisted, so replay
            # returns it as-is: captured_incomplete NEVER re-sends the prompt
            # (at-most-once contract, single initial marker). Issue #236: a
            # truncated capture lands here too (usable was flipped to False),
            # as does a re-read budget exhausted without a stable usable read
            # (the gate above keeps the more specific cause when one exists).
            receipt['status'] = 'captured_incomplete'
            if receipt['reason'] is None:
                receipt['reason'] = unusable_reason
        elif chrome_only:
            # Issue #228 case a2: only UI chrome was rendered (thinking
            # indicator, «Afficher plus»…); nothing usable was extracted but
            # the observation itself is evidence, not silence.
            receipt['status'] = 'captured_incomplete'
            if receipt['reason'] is None:
                receipt['reason'] = 'ui_chrome_capture'
        else:
            # #374 : une capture ancrée sur la sentinelle, non tronquée, complète et
            # rendue stable (DOM silencieux ou marqueur de fin rendu) prouve la
            # livraison, même sans vidange du composer ni événement WS. Sans
            # stabilité, une sentinelle écrite en cours de rédaction ne suffit pas.
            structurally_complete = (receipt['response_complete']
                                     and receipt.get('response_anchor') == 'sentinel'
                                     and receipt.get('output_complete') is True
                                     and bool(quiet or dom_marker))
            receipt['status'] = ('sent' if receipt['click_observed'] and
                                 (receipt['composer_emptied'] or completed or structurally_complete or
                                  bool(chosen and 'réflexion en cours' in chosen[0].lower()))
                                 else 'incertain')
            if receipt['status'] == 'sent' and receipt['response_observed'] \
                    and receipt['response_complete']:
                receipt['status'] = 'confirmed'
            if receipt['status'] == 'incertain' and receipt['reason'] is None:
                receipt['reason'] = 'evidence_incomplete'
    except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
        receipt.update(status='incertain', reason='pipe_unavailable')
    finally:
        if work_interstitial_dismissed > 0:
            receipt['work_interstitial_dismissed'] = work_interstitial_dismissed
            if work_interstitial_label is not None:
                receipt['work_interstitial_label'] = work_interstitial_label
        try:
            _persist_receipt(path, receipt)
        except (OSError, ValueError):
            # The initial marker is still present, so replay stays blocked.
            receipt.update(status='incertain', reason='receipt_update_failed')
    return receipt


