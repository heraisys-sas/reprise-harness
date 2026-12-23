#!/usr/bin/env python3
"""Owned CDP pipe probe, guarded ChatGPT Desktop dispatch and reply capture.

The official ChatGPT.app binary is launched as an owned child with its own
persistent profile. No Codex CLI, operator app, TCP DevTools port, or
implicit provider fallback. Dispatch requires a unique target and a durable
receipt; the send alone is NOT proof of business completion — the receipt's
captured reply (anchored rendered read + completion evidence) is.

Supported channel (#638): the CDP pipe held by the holder is the ONLY
supported way to drive ReChatGPT. Synthetic macOS input aimed at its window
(`CGEvent.postToPid`, scripted clicks/keys) is NOT supported: it has been
observed to make the child exit without any trace. The holder now records
that death once (pid, returncode, signal) on its stderr and `diag` answers
`child_exited` instead of a bare `pipe_unavailable`.
"""

import argparse
import json
import os
from pathlib import Path
import signal
import socket as socket_module
import stat
import subprocess
import sys
import threading
import time
import uuid

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claude_cdp_pipe import launch_cdp_process, terminate_chrome
import runtime_paths

import chatgpt_capture as _capture
import chatgpt_cdp as _cdp
import chatgpt_holder as _holder

from chatgpt_capture import *  # noqa: F401,F403
from chatgpt_cdp import *  # noqa: F401,F403
from chatgpt_holder import *  # noqa: F401,F403

# Explicit private symbol re-exports for backward compatibility with existing callers/tests.
from chatgpt_capture import (
    _CAPTURE_UNSTABLE_RE, _ECHO_NOISE, _capture_digest, _clear_own_draft,
    _cut_chrome_lines, _echo_words, _evaluate_send, _normalize, _occurrences,
    _owned_draft_prefix, _send_receipt, _squash, _strip_leading_chrome_lines,
    _usable_reply,
)
from chatgpt_cdp import (
    _POINTER_FIRE, _bounded_diag, _bundle_path, _claim_lock, _dispatch,
    _dispatch_enter, _load_receipt, _net_enable, _note_conversation,
    _persist_receipt, _private_directory, _receipt_path, _release_lock,
    _settled_composer_status,
)
from chatgpt_holder import (
    _APP_HELPERS, _EMPTY_LOCK_GRACE_SECONDS, _HOLDER_REQUEST_ATTEMPTS,
    _HOLDER_START_ATTEMPTS, _RELEASE_HELPERS, _SUPERVISED_RUNTIME,
    _blank_conversation, _child_exit_info, _client_replay,
    _close_secondary_pages, _encode_holder_frame, _fresh_conversation,
    _holder_connect, _holder_diag, _holder_dispatch, _holder_ensure,
    _holder_ensure_result, _holder_exchange, _holder_receipt,
    _holder_record_path, _holder_relaunch, _holder_release, _holder_sigterm,
    _holder_socket_path, _owns_profile, _pid_alive, _process_table,
    _read_holder_frame, _remove_holder_record, _request_holder,
    _serve_connection, _write_holder_record,
)

def _read_prompt(source):
    if source is None:
        return None, 'prompt_required'
    # 20k Unicode code points can occupy at most 80k UTF-8 bytes.
    limit = MAX_PROMPT_CHARS * 4 + 1
    try:
        if source == '-':
            raw = sys.stdin.buffer.read(limit)
        else:
            with open(source, 'rb') as handle:
                raw = handle.read(limit)
        if len(raw) >= limit:
            return None, 'prompt_too_large'
        prompt = raw.decode('utf-8')
    except (OSError, UnicodeError):
        return None, 'prompt_unreadable'
    if not prompt.strip():
        return None, 'prompt_required'
    if len(prompt) > MAX_PROMPT_CHARS:
        return None, 'prompt_too_large'
    return prompt, None

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    for cmd in ('inspect', 'probe', 'send', 'serve'):
        obj = sub.add_parser(cmd)
        obj.add_argument('--profile', default='default' if cmd != 'serve' else 'dedicated')
        obj.add_argument('--profile-root', type=Path, default=DEFAULT_PROFILE_ROOT)
        # Resolved at usage time (resolve_binary): None keeps the clone
        # preference alive for the dedicated profile (#254).
        obj.add_argument('--binary', type=Path, default=None)
        if cmd == 'send':
            obj.add_argument('--prompt-file', help="UTF-8 file or '-' for stdin")
            obj.add_argument('--request-key', help='Stable request identity; default hashes the prompt')
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        values = dict(binary=args.binary, profile_root=args.profile_root, name=args.profile)
        if args.action == 'send':
            prompt, error = _read_prompt(args.prompt_file)
            if error is not None:
                outcome = _send_receipt() | {'reason': error}
                if error == 'prompt_required':
                    parser.print_usage(sys.stderr)
                exit_code = 64 if error == 'prompt_required' else 2
            else:
                outcome = send(prompt, request_key=args.request_key, **values)
                exit_code = 0 if outcome.get('status') in ('sent', 'confirmed') else 2
        elif args.action == 'serve':
            # #564 : le holder n'est servi que par `reprise service-run chatgpt-holder`,
            # enfant de Reprise.app ; plus de holder lancé à la main.
            outcome = {'status': 'refused', 'ready': False, 'reason': 'managed_by_reprise'}
        else:
            outcome = (inspect(**values) if args.action == 'inspect'
                       else probe(**values))
    except (ValueError, OSError, RuntimeError) as exc:
        if args.action == 'send':
            outcome = _send_receipt() | {'reason': type(exc).__name__}
            exit_code = 2
        else:
            outcome = {'status': 'refused', 'ready': False, 'reason': type(exc).__name__}
    print(json.dumps(outcome, sort_keys=True, ensure_ascii=False))
    return exit_code if args.action == 'send' and 'exit_code' in locals() else (0 if args.action == 'inspect' or outcome.get('status') == 'ready' else 2)


if __name__ == '__main__':
    sys.exit(main())
