"""Registration order of the reusable-template globals (``src.templating.register_reusables``).

A template module is built against a *copy* of ``env.globals`` and its exported macros stay bound
to that copy, so a reusable that calls another one's macro — the printing picker opens the shared
modal without importing it — only works when every reusable is registered before any module is
built. Registering file-by-file snapshots a partial globals into each module instead: on Linux
(``iterdir`` yields directory-hash order) the picker can be built before the modal, and every
render of it dies with ``UndefinedError: 'modal' is undefined``. The Windows dev box happens to
yield roughly alphabetical order (``modal`` first), so the bug only ever showed up in the
container — which is exactly what these two tests pin down, in both orders.
"""

from jinja2 import Environment, FileSystemLoader
from src.templating import register_reusables

_MODAL = "{% macro render(title) %}<dialogue>{{ title }}{{ caller() }}</dialogue>{% endmacro %}"
_PICKER = ("{% macro render() %}{% call modal.render('Choose the printing') %}"
           "grid{% endcall %}{% endmacro %}")


def _setup(tmp_path):
    """A templates dir with the two reusables above, and a loader rooted at it."""
    directory = tmp_path / "reusables"
    directory.mkdir()
    (directory / "modal.html").write_text(_MODAL, encoding="utf-8")
    (directory / "picker.html").write_text(_PICKER, encoding="utf-8")
    env = Environment(loader=FileSystemLoader(tmp_path))
    return env, directory


def test_dependent_reusable_registered_first_still_resolves(tmp_path):
    """The pathological order that broke prod: the picker (which calls ``modal``) registered
    BEFORE the modal. File-by-file registration snapshotted a globals copy without ``modal``
    into the picker's module; the stand-in registration must not care about order."""
    env, directory = _setup(tmp_path)
    files = sorted(directory.iterdir(), key=lambda p: p.name, reverse=True)  # picker, modal
    register_reusables(env, files)

    out = env.from_string("{{ picker.render() }}").render()

    assert "Choose the printing" in out
    assert "grid" in out


def test_modal_first_order_still_works(tmp_path):
    """The order the Windows dev box happens to produce — the fix must not regress it."""
    env, directory = _setup(tmp_path)
    register_reusables(env, sorted(directory.iterdir()))  # modal, picker

    out = env.from_string("{{ picker.render() }}").render()

    assert "Choose the printing" in out
    assert "grid" in out
