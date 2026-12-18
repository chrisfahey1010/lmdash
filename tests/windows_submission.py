"""Private Windows source-test instrumentation, never packaged."""
import ctypes as C
import json
import subprocess

from lmdash.windows_process import _ProcessInfo


def trace_submissions(api, trace):
    """Observe the actual Win32 boundary without replacing the engine or Job."""
    create = api.CreateProcessW

    def observed(image, command, process_attrs, thread_attrs, inherit, flags, env, cwd, startup, info):
        before = command.value  # Win32 may edit the buffer in place.
        result = create(image, command, process_attrs, thread_attrs, inherit, flags, env, cwd, startup, info)
        if result and ' --port ' in before:
            pid = C.cast(info, C.POINTER(_ProcessInfo)).contents.pid
            with trace.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(dict(image=image, command=before, cwd=cwd, pid=pid)) + '\n')
        return result

    api.CreateProcessW = observed


def assert_submitted(trace, receipt, pid):
    argv = receipt['argv']
    expected = dict(image=argv[0], command=subprocess.list2cmdline(argv), cwd=receipt['working_directory'], pid=pid)
    records = [json.loads(line) for line in trace.read_text(encoding='utf-8').splitlines()]
    assert records[-1] == expected, 'Reviewed vector, working directory or listener PID differs from CreateProcessW'
