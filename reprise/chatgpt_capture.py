"""Extraction pure de réponse ChatGPT Desktop, filtrage chrome/écho et helpers DOM (#658)."""
import hashlib
import json
import re
from pathlib import Path




# Send is intentionally an outbound-only dispatch. Completion still requires
# an independently accepted Reprise submit_result, never a renderer observation.
MAX_PROMPT_CHARS = 20000
REQUEST_KEY = re.compile(r'[A-Za-z0-9_.:-]{1,128}\Z')
SEND_HELPERS = r"""
const visible = (element) => {
  const rect = element.getBoundingClientRect();
  const style = getComputedStyle(element);
  return rect.width > 0 && rect.height >= 12 && style.visibility !== 'hidden'
    && style.display !== 'none' && !element.readOnly;
};
const editors = () => [...document.querySelectorAll('textarea, [contenteditable="true"], [role="textbox"]')]
  .filter(e => visible(e) && e.getBoundingClientRect().width >= 80 && !e.disabled);
// #556 : le client actuel n'affiche le bouton d'envoi qu'une fois du texte
// saisi, et son libellé a évolué ; data-testid / id stables d'abord, libellé
// (anglais ou français) en repli.
const sendLabel = /^(send|envoyer)(\s+(message|prompt|le message|le prompt|la requête|l'invite))?$/i;
const sendButtons = () => [...document.querySelectorAll('button')].filter(visible)
  .filter(e => e.getAttribute('data-testid') === 'send-button'
    || e.id === 'composer-submit-button'
    || sendLabel.test((e.getAttribute('aria-label') || e.getAttribute('title') || '').trim()));
// Issue #226 (live evidence, 17 nov. 2026): the owl Electron client exposes
// neither turn selector family, and the conversation token stream is invisible
// to CDP (no EventSource, renderer JS issues no conversation fetch). Completion
// arrives as a Network.webSocketFrameReceived lifecycle event on the shared
// topics socket; the reply text is read from the rendered conversation via
// bodyProbe below.
const bodyProbe = () => {
  const workPromptPattern = /^(?:rester\s+(?:sur|dans)\s+chatgpt|stay\s+(?:in|on)\s+chatgpt|keep\s+(?:in|on)\s+chatgpt)$/i;
  let dismissedLabel = null;
  for (const el of document.querySelectorAll('button, [role="button"]')) {
    if (!visible(el) || el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
    const label = (el.innerText || el.textContent || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
    if (workPromptPattern.test(label)) {
      el.click();
      dismissedLabel = label;
      break;
    }
  }
  const chromeLabel = /^(?:afficher plus|afficher la réponse|afficher le raisonnement|réflexion en cours|réfléchit|reasoning|thinking)[\s.:…]*$|^durée d'exécution\s*:\s*\d+(?:[.,]\d+)?\s*(?:ms|s|sec|min)\.?$/i;
  const controls = document.querySelectorAll('button, [role="button"], [role="status"], [role="progressbar"]');
  const chrome = new Set([...controls].filter(element =>
    chromeLabel.test((element.innerText || element.getAttribute('aria-label') || '').trim())));
  const read = node => {
    if (node.nodeType === 3) return node.nodeValue;
    if (node.nodeType !== 1 || chrome.has(node) ||
        /^(SCRIPT|STYLE|NOSCRIPT|NAV|ASIDE)$/.test(node.tagName) ||
        (node.getAttribute && node.getAttribute('role') === 'navigation') ||
        (node.hasAttribute && (node.hasAttribute('data-sidebar-cycle-item') ||
                               node.hasAttribute('data-sidebar-archive-chatgpt-id')))) return '';
    const style = getComputedStyle(node);
    if (style.display === 'none' || style.visibility === 'hidden') return '';
    if (node.tagName === 'BR') return '\n';
    const text = [...node.childNodes].map(read).join('');
    return /^(block|flex|grid|list-item|table)/.test(style.display) ? '\n' + text + '\n' : text;
  };
  // Issue #228: anchored read of the assistant message containers themselves.
  // Only the LAST assistant container is read: concatenating every assistant
  // message welded earlier replies (each ending with the sentinel) into the
  // capture, and the Python cut at the FIRST sentinel then returned a stale
  // reply as confirmed (proven on live dispatchs c2/c3, 20/11/2026).
  const assistantProbe = () => {
    const assistants = [...document.querySelectorAll(
      '[data-message-author-role="assistant"]')];
    const last = assistants.length ? assistants[assistants.length - 1] : null;
    if (last) {
      const text = read(last);
      if (text) return {text: text.slice(-60000), selector:
        '[data-message-author-role="assistant"] (last)'};
    }
    // Fallback: last conversation turn that carries an assistant message.
    const turns = [...document.querySelectorAll(
      '[data-testid^="conversation-turn"]')]
      .filter(turn => turn.querySelector(
        '[data-message-author-role="assistant"]'));
    const turn = turns.length ? turns[turns.length - 1] : null;
    const text = turn ? read(turn) : '';
    return {text: text.slice(-60000), selector: text ?
      '[data-testid^="conversation-turn"] (assistant, last)' : null};
  };
  const assistant = assistantProbe();
  const mainTexts = [...document.querySelectorAll('main')].map(read).filter(t => t.trim());
  const convMarker = /vous avez dit|you said|chatgpt a dit|chatgpt said|REPRISE-CAPTURE-FIN/i;
  const mainMatch = mainTexts.find(t => convMarker.test(t));
  const rawText = mainMatch || (document.body ? read(document.body) : '');
  return {url: location.href, ready: document.readyState,
    text: rawText.slice(-60000), chrome_seen: chrome.size > 0,
    assistant_text: assistant.text, assistant_selector: assistant.selector,
    work_interstitial_dismissed: Boolean(dismissedLabel),
    work_interstitial_label: dismissedLabel,
    stream_len: window.__reprise_stream || 0,
    quiet_ms: window.__reprise_last_mutation ? (Date.now() - window.__reprise_last_mutation) : null};
};
function composerStatus(expected) {
  if (location.href !== 'app://-/index.html') return {status: 'target_changed'};
  const found = editors();
  if (found.length !== 1) return {status: 'selectors_stale', composer_count: found.length};
  const buttons = sendButtons();
  // #556 : avant insertion (expected === null), le composer vide n'a pas
  // forcément de bouton d'envoi ; seul un bouton ambigu (plusieurs) refuse.
  // Après insertion, exactement un bouton reste exigé avant tout envoi.
  if (expected === null ? buttons.length > 1 : buttons.length !== 1) {
    return {status: 'selectors_stale', send_button_count: buttons.length};
  }
  const editor = found[0];
  const text = editor.tagName === 'TEXTAREA' ? editor.value : editor.innerText;
  if (expected === null && text.trim().length) return {status: 'draft_conflict', draft_text: text.slice(0, 200)};
  if (expected !== null) {
    const norm = (value) => value.replace(/\s+/g, ' ').trim();
    if (norm(text) !== norm(expected)) {
      return {status: 'draft_mismatch', staged_text: text.slice(0, 120),
              staged_chars: text.length};
    }
  }
  if (expected !== null && buttons[0].disabled) return {status: 'send_disabled'};
  return {status: 'ready'};
}
function focusUniqueComposer() {
  const found = editors();
  if (found.length !== 1) return false;
  found[0].focus();
  return document.activeElement === found[0];
}
// Select the whole composer content so the following CDP Input.insertText
// REPLACES any leftover draft (PoC #161 recipe: Cmd+A then insertText).
function selectComposerContent() {
  const found = editors();
  if (found.length !== 1) return false;
  const editor = found[0];
  editor.focus();
  if (editor.tagName === 'TEXTAREA') {
    editor.select();
    return editor.selectionStart === 0 && editor.selectionEnd === editor.value.length;
  }
  const selection = document.getSelection();
  selection.removeAllRanges();
  const range = document.createRange();
  range.selectNodeContents(editor);
  selection.addRange(range);
  return document.getSelection().rangeCount === 1;
}
// Issue #308: erase ONLY the draft this holder inserted. The caller passes
// the normalized head of its own prompt; the composer is re-read here and a
// draft that does not start with that head is foreign and left untouched.
function clearOwnDraft(prefix) {
  const found = editors();
  if (found.length !== 1) return {status: 'selectors_stale'};
  const editor = found[0];
  const draftText = () => editor.tagName === 'TEXTAREA' ? editor.value : editor.innerText;
  const squash = (value) => value.replace(/\s+/g, ' ').trim();
  const current = squash(draftText());
  if (!current.length) return {status: 'already_empty'};
  if (!prefix.length || !current.startsWith(prefix)) return {status: 'foreign_draft'};
  if (!selectComposerContent()) return {status: 'select_failed'};
  // No synthetic DOM input event (renderer invariant): the editing command
  // goes through the editor's own input pipeline, textarea or ProseMirror.
  document.execCommand('delete');
  const remaining = squash(draftText()).length;
  return remaining ? {status: 'clear_failed', remaining_chars: remaining} : {status: 'cleared'};
}
function clickUniqueSend(expected) {
  const status = composerStatus(expected);
  if (status.status !== 'ready') return {clicked: false, status: status.status};
  const buttons = sendButtons().filter(e => !e.disabled);
  if (buttons.length !== 1) return {clicked: false, status: 'selectors_stale'};
  buttons[0].click();
  return {clicked: true, status: 'clicked'};
}
"""


# Issue #308: ownership of a staged draft is decided in Python (testable on
# the fake CDP) and re-checked by clearOwnDraft before any deletion.
DRAFT_OWNERSHIP_PREFIX_CHARS = 80


def _squash(text):
    return ' '.join(text.split())


def _owned_draft_prefix(prompt, staged):
    """Normalized head of prompt when the staged draft is provably ours, else None.

    send_disabled: composerStatus already matched the full expected text.
    draft_mismatch: the 120 first staged characters must start with the
    normalized head of the prompt (Reprise instruction + request_key).
    """
    if not isinstance(staged, dict):
        return None
    head = _squash(prompt)[:DRAFT_OWNERSHIP_PREFIX_CHARS]
    if not head:
        return None
    if staged.get('status') == 'send_disabled':
        return head
    if staged.get('status') == 'draft_mismatch':
        seen = staged.get('staged_text')
        if isinstance(seen, str) and _squash(seen).startswith(head):
            return head
    return None


def _clear_own_draft(transport, prompt, staged, receipt):
    """Pre-boundary only: erase the draft this holder inserted (issue #308).

    A foreign or unproven draft is never touched; the verdict is recorded in
    the receipt (draft_cleared, draft_clear_status). Never raises.
    """
    head = _owned_draft_prefix(prompt, staged)
    if head is None:
        receipt.update(draft_cleared=False, draft_clear_status='ownership_unproven')
        return
    try:
        verdict = _evaluate_send(transport, 'clearOwnDraft', head)
        status = verdict.get('status') if isinstance(verdict, dict) else None
        if status not in ('cleared', 'already_empty'):
            receipt.update(draft_cleared=False, draft_clear_status=status or 'clear_unconfirmed')
            return
        after = _evaluate_send(transport, 'composerStatus', None)
        emptied = isinstance(after, dict) and after.get('status') == 'ready'
        receipt.update(draft_cleared=emptied,
                       draft_clear_status=status if emptied else 'draft_remaining')
    except (TimeoutError, EOFError, RuntimeError, OSError, ValueError):
        receipt.update(draft_cleared=False, draft_clear_status='clear_exception')


def _evaluate_send(transport, function, *args):
    # JSON serialization keeps prompt contents out of interpolated JS source.
    values = ','.join(json.dumps(v, ensure_ascii=True) for v in args)
    expression = '(() => {\n' + SEND_HELPERS + '\nreturn ' + function + '(' + values + ');\n})()'
    return transport.evaluate(expression)


# Issue #226 (live evidence, 17 nov. 2026): the owl client streams no CDP
# EventSource and its renderer JS issues no conversation fetch; the token
# stream lives in the main process and is not observable over CDP. What the
# Network domain does deliver on the shared ws.chatgpt.com topics socket is
# the lifecycle: conversation-created and conversation-turn-complete. The
# reply TEXT is read from the rendered conversation (bodyProbe), anchored on
# the prompt echo, cut by an explicit sentinel when the model complied and
# else by the conversation footer; the retained extraction is the LAST
# anchored read (append-only conversation — longest seen is only a fallback).
COMPLETION_POLL_INTERVAL_SECONDS = 1.0
# Deep-reasoning turns ('Effort de réflexion : Élevé') can think for 60-90 s;
# the ws turn-complete event ends the wait, not the clock.
COMPLETION_TIMEOUT_SECONDS = 180
# Issue #228 (replaces the fixed 6 s settle): after the ws turn-complete
# event the renderer may still be painting the reply. Keep re-reading the
# DOM ONLY (never re-submit) within this total budget; each re-read is
# spaced by CAPTURE_REREAD_INTERVAL_SECONDS. Stop early once two successive
# reads are identical AND the read passes _usable_reply; a budget exhausted
# without that yields captured_incomplete with the cause preserved.
# Tune (26 nov. 2026): 8 s never saw two identical reads on long replies
# (digest kept changing while the painted cursor/labels settled); the budget
# is raised to 30 s and the digest ignores animated glyphs (_capture_digest).
CAPTURE_REREAD_BUDGET_SECONDS = 30.0
CAPTURE_REREAD_INTERVAL_SECONDS = 0.5
RESPONSE_EXCERPT_CHARS = 1500
MAX_PROMPT_CHARS = 20000
MAX_CAPTURE_CHARS = 58000
# JavaScript slices UTF-16 code units; reserve the full prompt and DOM overhead.
MAX_PROBE_CODE_UNITS = 2 * (MAX_PROMPT_CHARS + MAX_CAPTURE_CHARS + 4096)
SEND_HELPERS = SEND_HELPERS.replace('slice(-60000)',
                                    f'slice(-{MAX_PROBE_CODE_UNITS})')
REPLY_SENTINEL = 'REPRISE-CAPTURE-FIN'
REPLY_LABELS = ('chatgpt a dit', 'chatgpt said')
# Issue #228: rendered chrome lines cut from the captured reply. Matching is
# FULL-LINE ONLY (a line whose content, stripped then lowercased, equals one
# of these labels) — never a substring search, so a reply legitimately
# containing «Auto» (or any label inside a sentence) is never corrupted.
# French labels only, by design of the dedicated fr instance; extend here.
REPLY_CHROME_LINES = (
    'effort de réflexion',
    'auto',
    'réponse terminée',
)
# Footer markers include the «ChatGPT» prefix so the cut drops the whole
# closing sentence, not just its tail.
REPLY_FOOTERS = ('chatgpt peut faire des erreurs', 'chatgpt can make mistakes',
                 'peut faire des erreurs', 'can make mistakes')
# A receipt is only confirmed for a capture that is neither chrome nor a
# fragment. Threshold (issue #228, criterion 2): 80 non-blank chars — the
# known chrome labels together stay below ~70 chars, while typical delegate
# answers exceed 80. Short real replies (< 80 chars) without a sentinel are
# degraded to captured_incomplete: include the sentinel in the prompt to get
# a strict completion proof for a short expected answer.
MIN_USEFUL_REPLY_CHARS = 80
TURN_COMPLETE_MARKER = 'conversation-turn-complete'
# Issue #260 : la fenêtre d'ancrage — NetworkWS livre conversation-created
# sur le même socket à sujets partagés ; l'id extrait est porté dans le reçu
# durable (le followup n'y touche pas : la preuve de continuation au tour 2
# reste l'écho du prompt). Extraction bornée, best effort, jamais fatale.
CONVERSATION_CREATED_MARKER = 'conversation-created'
CONVERSATION_ID_PATTERN = re.compile(r'"conversation_id"\s*:\s*"([0-9a-fA-F-]{8,64})"')
# JSON control characters can expand to six ASCII bytes, even with ensure_ascii=False.
MAX_REQUEST_BYTES = 6 * MAX_PROMPT_CHARS + 1024
MAX_RESPONSE_BYTES = 6 * (MAX_CAPTURE_CHARS + RESPONSE_EXCERPT_CHARS) + 16384
# Tune (26 nov. 2026): durable receipts now carry the captured reply text
# (bounded by MAX_CAPTURE_CHARS), so the loader accepts receipts up to the
# same worst-case JSON size instead of the old 32 KiB window.
MAX_RECEIPT_BYTES = 6 * MAX_CAPTURE_CHARS + 32768
# Distinct window title for the dedicated instance (visible in Mission Control
# and window switchers); re-applied at dispatch start — the client resets it.
WINDOW_TITLE = 'ReChatGPT'
# Rendered completion marker (measured 17/11): the owl client prints it when
# the turn is done. DOM marker + ws event are the primary end signals.
COMPLETION_MARKERS = ('réponse terminée',)
# Targeted DOM change detection (issue #226): a MutationObserver injected on
# the dedicated renderer records that conversation rendering is active and
# when it goes quiet. The stream is a change signal only: the reply text is
# read from the rendered conversation (bodyProbe), never reconstructed from
# deltas (owl obfuscation makes delta reconstruction fragile). Intersection
# tracking adds nothing in the compact dedicated window and is left out.
# Quiet is a degraded fallback: deep thinking can hold the DOM still for a
# long time, so the threshold stays high (20 s).

STREAM_QUIET_MS = 20000
OBSERVER_SCRIPT = """
(() => {
  if (window.__reprise_observer) return 'already';
  window.__reprise_stream = 0;
  window.__reprise_last_mutation = 0;
  const observer = new MutationObserver((mutations) => {
    for (const m of mutations) {
      if (m.type === 'characterData' || m.type === 'childList') {
        window.__reprise_stream += 1;
        window.__reprise_last_mutation = Date.now();
      }
    }
  });
  observer.observe(document.body, {subtree: true, childList: true, characterData: true});
  window.__reprise_observer = observer;
  return 'armed';
})()
"""



def _normalize(text):
    return ' '.join((text or '').split())


def _occurrences(text, needle):
    """Every start index of needle in text (non-overlapping scan)."""
    index = text.find(needle)
    while index >= 0:
        yield index
        index = text.find(needle, index + len(needle))


# Tune (26 nov. 2026): the re-read digest must ignore glyphs the client
# animates while painting the reply (braille spinner frames, block cursors,
# zero-width joiners, variation selectors); otherwise a finished reply never
# shows two identical reads and the budget exhausts with the text in hand.
_CAPTURE_UNSTABLE_RE = re.compile(
    '[\u2800-\u28ff\u200b-\u200f\u2060\ufe0e\ufe0f\u258b\u258d]')


def _capture_digest(evidence):
    # Stable digest of one DOM read: whitespace-normalized, animated glyphs
    # stripped. Any real content change still changes the digest.
    return hashlib.sha256(
        _CAPTURE_UNSTABLE_RE.sub('', _normalize(evidence)).encode('utf-8')
    ).hexdigest()


def _cut_chrome_lines(rest):
    """Cut the reply at the first FULL chrome line (issue #228).

    A chrome label only matches when it forms a complete line of the rendered
    text («Auto» never matches as a substring). Returns (rest, cut_applied).
    """
    lines = rest.split('\n')
    for index, line in enumerate(lines):
        if line.strip().lower() in REPLY_CHROME_LINES:
            return '\n'.join(lines[:index]), True
    return rest, False


def _strip_leading_chrome_lines(rest):
    """Drop the LEADING full chrome lines of a multi-turn segment (issue #228).

    Between the previous sentinel and the last one lies the previous turn's
    chrome block followed by the current echo and reply; the first-chrome
    cut would otherwise keep only the empty prefix before that stale chrome
    block. Blank separator lines around the chrome block are skipped too.
    Returns (rest, stripped).
    """
    lines = rest.split('\n')
    index = 0
    while index < len(lines) and (not lines[index].strip()
                                  or lines[index].strip().lower() in REPLY_CHROME_LINES):
        index += 1
    return '\n'.join(lines[index:]), index > 0


def extract_reply(text, prompt, assistant_text=None):
    """Bounded extraction of the assistant reply from rendered conversation text.

    Anchored on the last occurrence of the prompt echo; cut by the explicit
    sentinel when present, else by the conversation footer. Returns
    (reply or None, anchor); never raises, never returns unbounded text.

    Issue #228: when the probe exposes non-empty assistant_text (the
    assistant message containers, anchored by DOM construction rather than
    by the prompt echo), it is preferred over the raw body text and keeps
    the same cut order (prompt echo when present, sentinel, footers); a
    missing prompt echo is then expected, not an error. Both paths end with
    the full-line chrome cut.

    Issue #236: the third element reports the detected total length of the
    reply before the defensive MAX_CAPTURE_CHARS ceiling, so a truncated
    capture can declare its incompleteness on the receipt instead of
    silently delivering a clipped answer as a complete one.
    """
    raw = assistant_text if assistant_text else text
    dom_anchored = bool(assistant_text)
    # Issue #228: anchor on the LAST sentinel BEFORE the chrome cut. In a
    # multi-turn aggregate the chrome labels of earlier turns precede the
    # current reply, so a chrome cut on the raw text would keep only an
    # earlier turn; between the previous sentinel and the last one lies the
    # current, chronologically last reply (proven on live dispatchs c2/c3,
    # 20/11/2026).
    last = (raw or '').rfind(REPLY_SENTINEL)
    sentinel_seen = last >= 0
    if sentinel_seen:
        previous = raw.rfind(REPLY_SENTINEL, 0, last)
        # Issue #246: a single sentinel is the tail of the prompt echo — the
        # reply has not been rendered yet. The echo keeps the whole user
        # preamble and the sentinel anchor bypasses the usable-length gate,
        # so the capture would confirm the prompt as the reply; the loop
        # must keep polling instead. Only prompts that themselves carry the
        # sentinel qualify: otherwise the single sentinel belongs to the
        # rendered reply, not to the echo.
        marker_probe = _normalize(prompt)
        if (previous < 0 and REPLY_SENTINEL in (prompt or '')
                and marker_probe and marker_probe in _normalize(raw)):
            return None, 'prompt_echo_only', 0
        start = previous + len(REPLY_SENTINEL) if previous >= 0 else 0
        raw = raw[start:last]
        raw, _ = _strip_leading_chrome_lines(raw or '')
        # Issue #246: in a multi-turn aggregate the previous sentinel is the
        # prior turn's reply, so when the current reply has not rendered yet
        # the cut segment is the bare prompt echo (live probe c9): the user
        # chrome label, no assistant label, and NOTHING after the echoed
        # prompt. A rendered reply leaves text after the echo (probes c6/c8;
        # #228 DOM aggregates keep it even without the assistant label), so
        # an empty tail beyond the echo proves the tail sentinel belongs to
        # the echo. Unlike the single-sentinel guard above, the prompt needs
        # no sentinel of its own; its trailing sentinel is excluded from the
        # probe because the segment cut stops right before it.
        segment_probe = _normalize(raw).lower()
        echo_probe = _normalize(prompt).lower().strip()
        sentinel_tail = REPLY_SENTINEL.lower()
        if echo_probe.endswith(sentinel_tail):
            echo_probe = echo_probe[:-len(sentinel_tail)].strip()
        # Issue #246 v3: when the prompt itself carries the sentinel, the
        # rendered echo contains that internal sentinel, so the LAST sentinel
        # sits inside the echoed prompt and the cut segment ends mid-prompt
        # (live probe c11, 20/11/2026): the full-prompt rfind of the guard
        # below can never match because the segment was truncated before the
        # prompt's end. The segment then ends with the prompt prefix before
        # the sentinel — proof the tail sentinel belongs to the echo, not to
        # a rendered reply (a rendered reply leaves ". Question: …" after the
        # internal sentinel, as proven by probe c10).
        # Issue #246 v4 (live probe c14, 20/11/2026): the decisive signature is
        # the mid-prompt cut WITHOUT an assistant label — the user chrome
        # (« vous avez dit ») is NOT required, the c14 double-wrap echo carries
        # none. A rendered reply leaves text after the prompt head before its
        # sentinel, so a segment ending exactly at the head proves the tail
        # sentinel belongs to the echo (live legit reply c10 keeps its anchor).
        prompt_head = (echo_probe[:echo_probe.find(sentinel_tail)].strip()
                       if sentinel_tail in echo_probe else '')
        if (prompt_head
                and not any(label in segment_probe for label in REPLY_LABELS)
                and segment_probe.endswith(prompt_head)):
            return None, 'prompt_echo_only', 0
        echo_position = segment_probe.rfind(echo_probe) if echo_probe else -1
        echo_tail = (segment_probe[echo_position + len(echo_probe):].strip()
                     if echo_position >= 0 else None)
        if ('vous avez dit' in segment_probe
                and not any(label in segment_probe for label in REPLY_LABELS)
                and echo_tail == ''):
            return None, 'prompt_echo_only', 0
    # Issue #228: the full-line chrome cut runs on the RAW rendered text —
    # _normalize flattens newlines, which would weld every chrome label into
    # the reply's own line and make the full-line match impossible.
    raw, chrome_cut = _cut_chrome_lines(raw or '')
    source = _normalize(raw)
    marker = _normalize(prompt)
    position = source.rfind(marker)
    if position < 0:
        if dom_anchored:
            rest = source
            anchor = 'assistant_container'
        else:
            return None, 'prompt_echo_missing', 0
    else:
        rest = source[position + len(marker):]
        anchor = 'end'
    if sentinel_seen:
        anchor = 'sentinel'
    cut = len(rest)
    lower = rest.lower()
    for footer in REPLY_FOOTERS:
        found = lower.find(footer)
        if 0 <= found < cut:
            cut = found
            # A footer inside the kept segment means the current turn never
            # reached its sentinel: the capture is incomplete, not complete.
            anchor = 'cut_before_sentinel' if sentinel_seen else 'footer'
    rest = rest[:cut]
    if chrome_cut and anchor in ('end', 'assistant_container'):
        anchor = 'chrome_line'
    labelled = False
    for label in REPLY_LABELS:
        head = rest.lower().find(label)
        if 0 <= head <= 40:
            rest = rest[head + len(label):]
            labelled = True
            break
    if position < 0 and not labelled:
        # Issue #288.2: on the DOM-anchored path the echo may not match the
        # prompt verbatim (markdown re-render, «Afficher plus» fold, segment
        # cut after the prompt's own internal sentinel), so the echo stayed at
        # the head of the capture. Cut after the LAST role label (footer
        # already removed) whose discarded prefix is itself the prompt echo:
        # a reply merely quoting «ChatGPT a dit» keeps its beginning, since
        # its prefix is not covered by the prompt. The #280 gate then judges
        # the kept tail like any other capture.
        lower = rest.lower()
        found = sorted(((index, len(label)) for label in REPLY_LABELS
                        for index in _occurrences(lower, label)), reverse=True)
        for index, size in found:
            if is_prompt_echo(rest[:index], prompt):
                rest = rest[index + size:]
                if anchor not in ('sentinel', 'cut_before_sentinel'):
                    anchor = 'role_label'
                break
    reply = rest.strip(' :\u00a0-\n\u00a0')
    if not reply:
        return None, anchor, len(rest)
    total = len(reply)
    if len(reply) > MAX_CAPTURE_CHARS:
        reply = reply[:MAX_CAPTURE_CHARS]
    return reply, anchor, total


# Issue #280: anchor-independent anti-echo gate. A capture whose words are
# almost all covered by word shingles of the prompt brings nothing the prompt
# did not already say: it is the echo (whole, clipped or re-rendered), never
# the reply, whatever the anchor (the cited sentinel bypassed every guard).
# Captures shorter than one shingle are not judged (a short «VERDICT: …»
# legitimately repeats words the prompt proposed).
ECHO_SHINGLE_WORDS = 5
ECHO_COVERAGE_RATIO = 0.8
_ECHO_NOISE = (REPLY_SENTINEL.lower(), 'vous avez dit', 'you said') + REPLY_LABELS


def _echo_words(text):
    lowered = _normalize(text).lower()
    for noise in _ECHO_NOISE:
        lowered = lowered.replace(noise, ' ')
    return re.findall(r'\w+', lowered)


def is_prompt_echo(reply, prompt):
    """True when the capture adds no content of its own to the prompt."""
    words = _echo_words(reply)
    size = ECHO_SHINGLE_WORDS
    if len(words) < size or not prompt:
        return False
    prompt_words = _echo_words(prompt)
    shingles = {tuple(prompt_words[i:i + size])
                for i in range(len(prompt_words) - size + 1)}
    covered = [False] * len(words)
    for i in range(len(words) - size + 1):
        if tuple(words[i:i + size]) in shingles:
            covered[i:i + size] = [True] * size
    return sum(covered) >= ECHO_COVERAGE_RATIO * len(words)


def _usable_reply(reply, anchor=None, prompt=None):
    if not reply:
        return False, 'no_reply_text'
    if anchor == 'cut_before_sentinel':
        return False, 'capture_cut_before_sentinel'
    if prompt and is_prompt_echo(reply, prompt):
        return False, 'capture_is_prompt_echo'
    if anchor != 'sentinel' and sum(not ch.isspace() for ch in reply) < MIN_USEFUL_REPLY_CHARS:
        return False, 'capture_too_short'
    return True, None


def _send_receipt():
    return {
        'status': 'refused', 'reason': None, 'attempted': False,
        'click_observed': False, 'user_message_count_before': None,
        'user_message_count_after': None, 'user_confirmed': False,
        'composer_emptied': False, 'response_observed': False,
        'response_complete': False, 'operator_isolation_verified': False,
        'conversation_id': None,
        'transport': 'cdp-pipe',
    }


