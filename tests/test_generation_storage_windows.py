"""Actual Windows storage transactions use excluded bytes, never scientific authority."""
import os
from pathlib import Path
import pytest
from pipeline.learned_comparison import contracts as c
from pipeline.learned_comparison import generator as g
from pipeline.learned_comparison.generation_storage_windows import GenerationBudget3

pytestmark=pytest.mark.skipif(os.name!='nt',reason='actual Win32 ownership boundary')

def make_budget(tmp_path,limit=1000):
    root=tmp_path/'artifacts'
    root.mkdir()
    return root,GenerationBudget3([root],output=root,protected=[],limit=limit)

def frontier_bytes(attempt=None, next_index=0, last=None):
    return c.canonical_bytes(dict(schema=g._CAMPAIGN_FRONTIER,plan_sha256='a'*64,
                                  next=next_index,last_sha256=last,attempt=attempt))

def frontier_attempt(ready=None):
    return dict(ordinal=0,intent_sha256='b'*64,ready_sha256=ready)

@pytest.mark.parametrize('new',[frontier_bytes(next_index=1,last='d'*64),
                                frontier_bytes(frontier_attempt('c'*64)),
                                b'{}',b'{"next":0,"next":1}'])
def test_frontier_cannot_skip_intent_or_ready(new):
    from pipeline.learned_comparison.generation_storage_windows import _frontier_transition
    with pytest.raises((c.ContractError,ValueError)):
        _frontier_transition(frontier_bytes(),new)


def test_inplace_frontier_keeps_identity_and_denies_external_mutation(tmp_path):
    root=tmp_path/'artifacts';root.mkdir()
    gov=tmp_path/'governance';gov.mkdir()
    frontier=gov/'frontier.json';frontier.write_bytes(frontier_bytes())
    frontier.with_name(frontier.name+'.lease').write_bytes(b'lease')
    budget=GenerationBudget3([root],output=root,protected=[],frontier=frontier,frontier_inplace=True)
    with budget.scope():
        identity=budget.records[frontier].identity
        assert frontier.read_bytes()==budget.read_frontier()==frontier_bytes()
        with pytest.raises(OSError):
            frontier.write_bytes(b'foreign')
        with pytest.raises(OSError):
            frontier.rename(gov/'moved')
        g._durable_write(frontier,frontier_bytes(frontier_attempt()),overwrite=True)
        assert frontier.read_bytes()==budget.read_frontier()==frontier_bytes(frontier_attempt())
        assert budget.records[frontier].identity==identity
        assert not frontier.with_name(frontier.name+'.pending').exists()
        g._durable_write(frontier,frontier_bytes(frontier_attempt('c'*64)),overwrite=True)
        g._durable_write(frontier,frontier_bytes(next_index=1,last='d'*64),overwrite=True)
        assert budget.read_frontier()==frontier_bytes(next_index=1,last='d'*64)
        budget.check('test')


def test_inplace_frontier_failure_is_sticky_and_preserves_bytes(tmp_path,monkeypatch):
    root=tmp_path/'artifacts';root.mkdir()
    gov=tmp_path/'governance';gov.mkdir()
    frontier=gov/'frontier.json';frontier.write_bytes(frontier_bytes())
    frontier.with_name(frontier.name+'.lease').write_bytes(b'lease')
    budget=GenerationBudget3([root],output=root,protected=[],frontier=frontier,frontier_inplace=True)
    with pytest.raises((OSError,c.ContractError)):
        with budget.scope():
            def interrupted(handle,raw):
                budget.native.k.SetFilePointerEx(handle,0,None,0)
                raise OSError('injected frontier interruption')
            monkeypatch.setattr(budget.native,'write_control',interrupted)
            with pytest.raises(OSError,match='interruption'):
                g._durable_write(frontier,frontier_bytes(frontier_attempt()),overwrite=True)
    assert frontier.read_bytes()==frontier_bytes()
    assert budget.failure is not None
    assert budget.opened_count==budget.closed_count


def test_inplace_frontier_torn_write_cannot_be_accepted(tmp_path,monkeypatch):
    root=tmp_path/'artifacts';root.mkdir()
    gov=tmp_path/'governance';gov.mkdir()
    frontier=gov/'frontier.json';frontier.write_bytes(frontier_bytes())
    frontier.with_name(frontier.name+'.lease').write_bytes(b'lease')
    budget=GenerationBudget3([root],output=root,protected=[],frontier=frontier,frontier_inplace=True)
    with pytest.raises(c.ContractError):
        with budget.scope():
            original=budget.native.write_control
            def torn(handle,raw):
                original(handle,raw[:4])
                raise OSError('injected after partial durable write')
            monkeypatch.setattr(budget.native,'write_control',torn)
            with pytest.raises(OSError):
                g._durable_write(frontier,frontier_bytes(frontier_attempt()),overwrite=True)
    assert frontier.read_bytes()==frontier_bytes(frontier_attempt())[:4]
    assert budget.failure is not None
    assert budget.opened_count==budget.closed_count

def test_actual_durable_writer_counts_old_pending_and_releases_handles(tmp_path):
    root,b=make_budget(tmp_path,limit=100)
    with pytest.raises(c.ContractError,match='disk budget'):
        with b.scope():
            g._durable_write(root/'first',b'a'*60)
            assert b.check()==60
            g._durable_write(root/'copied',b'b'*41)
    assert (root/'first').read_bytes()==b'a'*60
    assert not (root/'copied').exists()
    assert b.closed_count==b.opened_count

def test_actual_successful_move_and_directory_lifecycle(tmp_path):
    root,b=make_budget(tmp_path)
    with b.scope():
        g._durable_directory(root/'stage')
        g._durable_write(root/'stage'/'row',b'hello')
        b.remove([root/'stage'/'row'])
        b.remove_directory(root/'stage')
        assert b.check()==0
    assert not (root/'stage').exists()

def test_distant_named_stream_fails_complete_barrier_and_stays_sticky(tmp_path):
    root,b=make_budget(tmp_path)
    (root/'immutable').write_bytes(b'known')
    with pytest.raises(c.ContractError,match='stream'):
        with b.scope():
            Path(str(root/'immutable')+':hidden').write_bytes(b'unowned')
            b.check()
    with pytest.raises(c.ContractError,match='failed'):
        b.check()
    assert Path(str(root/'immutable')+':hidden').read_bytes()==b'unowned'

def test_identical_bytes_replacement_between_writer_close_and_reacquire_refuses(tmp_path,monkeypatch):
    root,b=make_budget(tmp_path)
    with pytest.raises(c.ContractError,match='identity'):
        with b.scope():
            original=b._reacquire
            def substitute(tx):
                tx.pending.unlink()
                tx.pending.write_bytes(b'payload')
                return original(tx)
            monkeypatch.setattr(b,'_reacquire',substitute)
            g._durable_write(root/'final',b'payload')
    assert not (root/'final').exists()
    assert any(p.read_bytes()==b'payload' for p in root.iterdir())

def test_real_stream_link_lifecycle_keeps_numerics_and_final_single_link(tmp_path):
    from test_learned_generator import _fixture_context
    unit=g.generate_fixture_unit(g.SourceSlot('N01',0,'train',0))
    root=tmp_path/'artifacts'
    context,protocol=_fixture_context(root,unit)
    b=GenerationBudget3([root],output=root,protected=[])
    with b.scope():
        source,frames=g.write_fixture_unit(unit,context=context,protocol_ref=protocol)
        assert b.check()==sum(p.stat().st_size for p in root.iterdir())
        assert all((root/r['path']).stat().st_nlink==1 for r in (source,*frames))
    assert b.opened_count==b.closed_count and b.transactions==2
    assert not any(p.name.startswith('.stream-') for p in root.iterdir())

def test_exclusive_borrowed_lease_handles_are_used_without_reopen_or_owner_close(tmp_path,monkeypatch):
    root,b=make_budget(tmp_path)
    gov=tmp_path/'governance'
    gov.mkdir()
    frontier=gov/'frontier'
    frontier.write_bytes(b'frontier')
    first=frontier.with_name('frontier.lease')
    first.write_bytes(b'first')
    second=root/'.generation.lease'
    second.write_bytes(b'second')
    b=GenerationBudget3([root],output=root,protected=[gov],frontier=frontier)
    with g._campaign_lease(first) as a,g._campaign_lease(second) as z:
        opened=b.native.opened
        def no_reopen(path,*args,**kwargs):
            assert path not in (first,second),'exclusive borrowed lease was reopened'
            return opened(path,*args,**kwargs)
        monkeypatch.setattr(b.native,'opened',no_reopen)
        with b.scope(leases=(a,z),scientific=True):
            assert b.check()==len(b'frontierfirstsecond')
        assert b.native.hash(a.handle)==c.digest(b'first')
        assert b.native.hash(z.handle)==c.digest(b'second')
    assert b.opened_count==b.closed_count

@pytest.mark.parametrize('directory',[False,True])
def test_named_stream_with_restored_metadata_refuses_on_files_and_directories(tmp_path,directory):
    from pipeline.learned_comparison.generation_storage_windows import Basic
    import ctypes
    root,b=make_budget(tmp_path)
    path=root/'owned'
    if directory:
        path.mkdir()
    else:
        path.write_bytes(b'normal')
    with pytest.raises(c.ContractError,match='stream'):
        with b.scope():
            held=b.records[path]
            basic=b.native.query(held.handle,0,Basic())
            Path(str(path)+':hidden').write_bytes(b'foreign-stream')
            h=b.native.k.CreateFileW(str(path),0x100,7,None,3,0x02200000,None)
            assert h!=ctypes.c_void_p(-1).value
            try:
                assert b.native.k.SetFileInformationByHandle(h,0,ctypes.byref(basic),ctypes.sizeof(basic))
            finally:
                b.native.k.CloseHandle(h)
            assert b.native.basics(held.handle)==held.basic
            b.check('before-acceptance')
    assert Path(str(path)+':hidden').read_bytes()==b'foreign-stream'

def test_foreign_neighbor_during_controlled_write_refuses_and_retains_pending(tmp_path,monkeypatch):
    from pipeline.learned_comparison.generation_storage_windows import WriteTransaction
    root,b=make_budget(tmp_path)
    original=WriteTransaction.flushed
    def inject(tx,file):
        original(tx,file)
        (root/'foreign').write_bytes(b'unowned')
    monkeypatch.setattr(WriteTransaction,'flushed',inject)
    with pytest.raises(c.ContractError,match='namespace'):
        with b.scope():
            g._durable_write(root/'final',b'owned')
    assert (root/'foreign').read_bytes()==b'unowned'
    assert not (root/'final').exists()
    assert any(p.name.startswith('.pending-') for p in root.iterdir())

def test_external_hardlink_refuses_complete_barrier_without_deleting_it(tmp_path):
    root,b=make_budget(tmp_path)
    path=root/'owned'
    path.write_bytes(b'known')
    outside=tmp_path/'outside'
    with pytest.raises(c.ContractError,match='hardlink'):
        with b.scope():
            os.link(path,outside)
            b.check()
    assert outside.read_bytes()==b'known'

def test_size_only_scientific_writer_cannot_bypass_original_transaction(tmp_path):
    from pipeline.learned_comparison import generation_budget as storage
    root,b=make_budget(tmp_path)
    with pytest.raises(c.ContractError,match='intended payload'):
        with b.scope():
            with storage.writing(root/'untracked',3):
                pytest.fail('size-only reservation authorized bytes')
    assert not list(root.iterdir())

def campaign_fixture(tmp_path,slots=None,*,frontier_inplace=False):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from test_learned_generator import _fixture_context
    slots=slots or (g.SourceSlot('N01',0,'train',0),)
    root=tmp_path/'artifacts'
    gov=tmp_path/'governance'
    gov.mkdir()
    context,protocol=_fixture_context(root,g.generate_fixture_unit(slots[0]))
    (root/'.generation.lease').write_bytes(b'excluded output lease')
    frontier=gov/'frontier.json'
    frontier.with_name('frontier.json.lease').write_bytes(b'excluded frontier lease')
    entries=tuple(g._campaign_entry({},slot)[0] for slot in slots)
    plan=c.digest(c.canonical_bytes({'excluded-entries':entries}))
    frontier.write_bytes(c.canonical_bytes({'schema':g._CAMPAIGN_FRONTIER,'plan_sha256':plan,'next':0,'last_sha256':None,'attempt':None}))
    draws=[]
    budgets=[]
    @contextmanager
    def authorize(ordinal,slot,entry):
        def make_unit():
            draws.append(ordinal)
            return g.generate_fixture_unit(slot)
        yield make_unit,lambda:None
    def run():
        budget=GenerationBudget3([root],output=root,protected=[gov],frontier=frontier,
                                 frontier_inplace=frontier_inplace)
        budgets.append(budget)
        return g._run_campaign(context,protocol,plan_sha256=plan,slots=slots,entries=entries,
                               frontier_path=frontier,expected_frontier_sha256=c.digest(frontier.read_bytes()),
                               end=len(slots),max_wall_seconds=30,authorize=authorize,budget=budget)
    return SimpleNamespace(root=root,governance=gov,frontier=frontier,context=context,protocol=protocol,
                           draws=draws,budgets=budgets,run=run)

def test_actual_accounted_campaign_with_exclusive_leases_and_no_redraw_on_resume(tmp_path):
    f=campaign_fixture(tmp_path)
    result=f.run()
    assert result['complete'] and result['source_count']==result['frame_count']==1
    assert f.draws==[0]
    assert not (f.root/'.generation/attempt-00000/artifacts').exists()
    assert f.run()==result and f.draws==[0]
    assert all(b.opened_count==b.closed_count for b in f.budgets)


def test_actual_inplace_frontier_campaign_and_verified_resume(tmp_path):
    slots=(g.SourceSlot('N01',0,'train',0),g.SourceSlot('N01',0,'train',1))
    f=campaign_fixture(tmp_path,slots,frontier_inplace=True)
    result=f.run()
    assert result['complete'] and result['source_count']==2 and f.draws==[0,1]
    assert not f.frontier.with_name('frontier.json.pending').exists()
    assert f.run()==result and f.draws==[0,1]
    assert all(b.opened_count==b.closed_count for b in f.budgets)

def test_actual_ready_barrier_refuses_distant_named_stream_before_completed_frontier(tmp_path,monkeypatch):
    f=campaign_fixture(tmp_path)
    original=g._unit_hashes
    def poison(unit):
        value=original(unit)
        Path(str(f.root/'generator-protocol.json')+':unowned').write_bytes(b'foreign')
        return value
    monkeypatch.setattr(g,'_unit_hashes',poison)
    with pytest.raises(c.ContractError,match='stream'):
        f.run()
    assert f.draws==[0]
    frontier=c.strict_loads(f.frontier.read_bytes())
    assert frontier['next']==0 and frontier['attempt']['ready_sha256'] is None
    assert not (f.root/'.generation/attempt-00000/ready.json').exists()

def test_adversarial_policy2_scope_and_campaign_cannot_silently_migrate(monkeypatch):
    from pipeline.learned_comparison import authority as a
    slot=('N12',0,'train',0)
    row=dict(zip(('family','regime','split','unit'),slot,strict=True))
    request=c.canonical_bytes({'schema':'softqp.r4.generate-source-request/1','slot':row})
    legacy=c.canonical_bytes({'schema':'softqp.r4.generate-source-policy/2','slot':row})
    scope=a._GeneratorWorkerScope(object(),c.digest(request),c.digest(legacy),slot)
    monkeypatch.setattr(a,'_worker_policy',lambda *args,**kwargs:legacy)
    with pytest.raises(c.ContractError,match='launch policy'):
        a._require_generator_scope(scope,slot)
    fields=('approval','product_root','engine_root','design_root','output_root','locks','protocol',
            'artifact_roots','max_artifact_bytes','supervisor_root','supervisor_allowance_bytes',
            'plan','frontier','end','max_wall_seconds')
    policy={key:None for key in fields}
    policy['schema']='softqp.r4.generate-campaign-policy/2'
    monkeypatch.setattr(a,'campaign_worker_policy',lambda *args,**kwargs:(policy,'1'*64))
    monkeypatch.setattr(g,'_dispatch_context',lambda *args:pytest.fail('old policy reached authority or output'))
    raw=c.canonical_bytes({'schema':'softqp.r4.generate-campaign-request/1','plan_sha256':'2'*64})
    with pytest.raises(c.ContractError,match='unknown campaign dispatch schema'):
        g.dispatch_registered_campaign(raw,object())


def test_adversarial_nested_reservation_cannot_be_caught_to_accept_outer_state(tmp_path):
    from pipeline.learned_comparison import generation_budget as storage
    root,b=make_budget(tmp_path)
    with pytest.raises(c.ContractError,match="failed"):
        with b.scope():
            with storage.writing(root/"first",1,expected_sha256=c.digest(b"x")):
                with pytest.raises(c.ContractError,match="overlapping"):
                    with storage.writing(root/"second",1,expected_sha256=c.digest(b"x")):
                        pytest.fail("nested reservation reached bytes")
    assert not list(root.iterdir())


def test_adversarial_audit_cannot_overlap_a_writer_or_rebaseline_its_temporary(tmp_path):
    from pipeline.learned_comparison import generation_budget as storage
    root,b=make_budget(tmp_path)
    with pytest.raises(c.ContractError,match="failed"):
        with b.scope():
            with storage.writing(root/"first",1,expected_sha256=c.digest(b"x")):
                with pytest.raises(c.ContractError,match="overlapping"):
                    b.check()
    assert not list(root.iterdir())


def test_adversarial_scope_close_failure_does_not_mask_original_exception(tmp_path,monkeypatch):
    root,b=make_budget(tmp_path)
    original_close=b.native.close
    def close_then_report(handle):
        original_close(handle)
        raise c.ContractError("excluded close error after real closure")
    with pytest.raises(RuntimeError,match="original failure") as observed:
        with b.scope():
            monkeypatch.setattr(b.native,"close",close_then_report)
            raise RuntimeError("original failure")
    assert "close also failed" in " ".join(observed.value.__notes__)
    assert b.failure=="original failure"


def test_adversarial_internal_path_alias_refuses_before_temporary_creation(tmp_path):
    root,b=make_budget(tmp_path)
    with pytest.raises(c.ContractError):
        with b.scope():
            g._durable_write(root/"alias:stream",b"x")
    assert not list(root.iterdir())


def test_adversarial_caught_overlap_after_flush_cannot_publish_failed_transaction(tmp_path,monkeypatch):
    from pipeline.learned_comparison.generation_storage_windows import WriteTransaction
    root,b=make_budget(tmp_path)
    original=WriteTransaction.flushed
    def failed_but_caught(tx,file):
        original(tx,file)
        with pytest.raises(c.ContractError,match="overlapping"):
            b.check()
    monkeypatch.setattr(WriteTransaction,"flushed",failed_but_caught)
    with pytest.raises(c.ContractError,match="failed"):
        with b.scope():
            g._durable_write(root/"final",b"payload")
    assert not (root/"final").exists()
    assert any(p.read_bytes()==b"payload" for p in root.iterdir())

def test_adversarial_caught_payload_hook_error_cannot_publish_or_succeed(tmp_path):
    from pipeline.learned_comparison import generation_budget as storage
    root,b=make_budget(tmp_path)
    raw=b'original-intended'
    with pytest.raises(c.ContractError,match='failed'):
        with b.scope():
            with storage.writing(root/'final',len(raw),expected_sha256=c.digest(raw)) as tx:
                with pytest.raises(c.ContractError,match='differs'):
                    tx.validate(root/'final',b'wrong','move')
                g._durable_write_bytes(root/'final',raw,transaction=tx)
    assert not (root/'final').exists() and b.failure is not None
    assert not b._lock.locked()

def test_adversarial_completed_scope_cannot_certify_new_foreign_state(tmp_path):
    root,b=make_budget(tmp_path)
    with b.scope():
        g._durable_write(root/'original',b'abc')
    (root/'late-foreign').write_bytes(b'unaccounted')
    with pytest.raises(c.ContractError,match='live|closed'):
        b.check('after-scope')
    assert (root/'late-foreign').read_bytes()==b'unaccounted'

def test_adversarial_transaction_close_preserves_primary_and_releases_lock(tmp_path,monkeypatch):
    import tempfile
    from pipeline.learned_comparison import generation_budget as storage
    root,b=make_budget(tmp_path)
    payload=b'known'
    observed=None
    try:
        with b.scope():
            with storage.writing(root/'final',len(payload),expected_sha256=c.digest(payload)) as tx:
                with tempfile.NamedTemporaryFile(dir=root,prefix='.pending-',delete=False) as file:
                    tx.created(Path(file.name),file)
                    file.write(payload)
                    file.flush()
                    os.fsync(file.fileno())
                    tx.flushed(file)
                tx.reacquire_pending()
                pending=tx.held.handle
                original=b.native.close
                def secondary(handle):
                    original(handle)
                    if handle==pending:
                        raise c.ContractError('secondary close failure after actual closure')
                monkeypatch.setattr(b.native,'close',secondary)
                raise RuntimeError('original primary failure')
    except BaseException as error:
        observed=error
    assert type(observed) is RuntimeError and str(observed)=='original primary failure'
    assert not b._lock.locked()
    assert b.failure=='original primary failure'
    assert 'close' in ' '.join(getattr(observed,'__notes__',()))


def test_excluded_32_frame_campaign_uses_real_policy3_custody(tmp_path):
    """Exercise the actual trajectory writer, journal and custody barriers on Windows.

    This excluded software control cannot qualify representative-population
    capacity or authorize a scientific draw.
    """
    slot = g.SourceSlot('N12', 5, 'train', 0)
    fixture = campaign_fixture(tmp_path, slots=(slot,))
    result = fixture.run()
    assert result['complete'] and result['source_count'] == 1 and result['frame_count'] == 32
    assert fixture.draws == [0]
    budget, = fixture.budgets
    assert budget.census_count >= 8 and budget.transactions > 32
    assert budget.opened_count == budget.closed_count
    assert not (fixture.root / '.generation/attempt-00000/artifacts').exists()
    assert (fixture.root / '.generation/00000.json').is_file()


def test_fresh_policy3_publication_rehashes_stage_protocol(tmp_path, monkeypatch):
    fixture = campaign_fixture(tmp_path)
    publish = g._publish_campaign_unit
    original_read = g.i1._read
    observed = []

    def refuse_stage_protocol(root, path, expected):
        if root.name == "artifacts" and path == fixture.context.catalog[
            next(iter(fixture.context.catalog))
        ]["path"]:
            observed.append(path)
            raise c.ContractError("changed staged protocol")
        return original_read(root, path, expected)

    def guarded(*args, **kwargs):
        assert kwargs["fresh_stage"] is True
        with monkeypatch.context() as patch:
            patch.setattr(g.i1, "_read", refuse_stage_protocol)
            return publish(*args, **kwargs)

    monkeypatch.setattr(g, "_publish_campaign_unit", guarded)
    with pytest.raises(c.ContractError, match="changed staged protocol"):
        fixture.run()
    assert observed
    assert not (fixture.root / "fixture-N01-r0-train-u00").exists()


def test_policy3_fresh_publish_checks_target_bytes_and_revalidates_on_resume(tmp_path, monkeypatch):
    fixture = campaign_fixture(tmp_path)
    original = g._check_campaign_result
    calls = []

    def observe(context, *args, **kwargs):
        calls.append(context.root)
        return original(context, *args, **kwargs)

    monkeypatch.setattr(g, "_check_campaign_result", observe)
    result = fixture.run()
    assert result["complete"]
    assert fixture.root not in calls
    assert any(path.name == "artifacts" and path != fixture.root for path in calls)
    count = len(calls)
    assert fixture.run() == result
    assert len(calls) > count and calls[-1] == fixture.root


def test_fresh_policy3_refuses_changed_completion_before_frontier(tmp_path, monkeypatch):
    fixture = campaign_fixture(tmp_path)
    original = g._campaign_file

    def changed_completion(path):
        raw = original(path)
        if path.name == "00000.json":
            return raw + b" "
        return raw

    monkeypatch.setattr(g, "_campaign_file", changed_completion)
    with pytest.raises(c.ContractError, match="committed campaign row differs"):
        fixture.run()
    assert (fixture.root / ".generation/attempt-00000/artifacts").is_dir()


def test_fresh_policy3_refuses_result_mutated_after_publication(tmp_path, monkeypatch):
    fixture = campaign_fixture(tmp_path)
    publish = g._publish_campaign_unit

    def changed_result(*args, **kwargs):
        publish(*args, **kwargs)
        args[6]["source"]["sha256"] = "0" * 64

    monkeypatch.setattr(g, "_publish_campaign_unit", changed_result)
    with pytest.raises(c.ContractError, match="result changed during publication"):
        fixture.run()
    assert not (fixture.root / ".generation/00000.json").exists()


def test_fresh_policy3_rejects_changed_target_bytes(tmp_path, monkeypatch):
    fixture = campaign_fixture(tmp_path)
    original = g.phase._open_bytes

    def changed(root, relative, **kwargs):
        raw = original(root, relative, **kwargs)
        if root == fixture.root and relative.endswith("-source.json"):
            return raw + b" "
        return raw

    monkeypatch.setattr(g.phase, "_open_bytes", changed)
    with pytest.raises(c.ContractError, match="published artifact byte identity differs"):
        fixture.run()
    assert not (fixture.root / ".generation/00000.json").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows case-insensitive aliases")
def test_published_exact_rejects_case_alias(tmp_path):
    path = tmp_path / "Source.json"
    path.write_bytes(b"original")
    ref = {"path": "Source.json", "sha256": c.digest(b"original")}
    assert g._read_published_exact(tmp_path, ref) == b"original"
    with pytest.raises(c.ContractError, match="case|alias"):
        g._read_published_exact(tmp_path, {**ref, "path": "source.json"})


def test_fresh_stage_rechecks_bytes_without_durable_rewrites(tmp_path, monkeypatch):
    fixture = campaign_fixture(tmp_path)
    write = g._durable_write
    rewrites = []

    def observed(path, raw, **kwargs):
        if "artifacts" in path.parts and kwargs.get("overwrite"):
            rewrites.append(path)
        return write(path, raw, **kwargs)

    monkeypatch.setattr(g, "_durable_write", observed)
    assert fixture.run()["complete"]
    assert not rewrites


def test_fresh_stage_refuses_changed_bytes_after_graph_validation(tmp_path, monkeypatch):
    fixture = campaign_fixture(tmp_path)
    check = g._check_campaign_result
    read = g.i1._read
    validated = False

    def checked(*args, **kwargs):
        nonlocal validated
        refs = check(*args, **kwargs)
        validated = True
        return refs

    def changed(root, path, expected):
        if validated and root.name == "artifacts":
            raise c.ContractError("changed staged bytes")
        return read(root, path, expected)

    monkeypatch.setattr(g, "_check_campaign_result", checked)
    monkeypatch.setattr(g.i1, "_read", changed)
    with pytest.raises(c.ContractError, match="changed staged bytes"):
        fixture.run()
    assert not (fixture.root / ".generation/attempt-00000/ready.json").exists()


def test_private_stage_defers_public_writer_until_full_graph_admission(tmp_path, monkeypatch):
    fixture = campaign_fixture(tmp_path)
    calls = []
    original = g.stream.write_stream_artifact

    def observed(*args, **kwargs):
        calls.append(args[1])
        return original(*args, **kwargs)

    monkeypatch.setattr(g.stream, "write_stream_artifact", observed)
    assert fixture.run()["complete"]
    assert not calls
    assert (fixture.root / ".generation/00000.json").is_file()


def test_private_stage_rejects_invalid_graph_before_ready(tmp_path, monkeypatch):
    fixture = campaign_fixture(tmp_path)
    original = g.stream.stream_document

    def damaged(kind, *args, **kwargs):
        document = original(kind, *args, **kwargs)
        if kind == g.stream.FRAME:
            document["content_sha256"] = "0" * 64
        return document

    monkeypatch.setattr(g.stream, "stream_document", damaged)
    with pytest.raises(c.ContractError):
        fixture.run()
    assert not (fixture.root / ".generation/attempt-00000/ready.json").exists()
    assert c.strict_loads(fixture.frontier.read_bytes())["next"] == 0
    assert not (fixture.root / "fixture-N01-r0-train-u00").exists()

@pytest.mark.parametrize("mutation", ["scope", "path", "identity"])
def test_private_stage_refuses_foreign_scope_or_artifact(tmp_path, monkeypatch, mutation):
    fixture = campaign_fixture(tmp_path)
    original = g._write_private_stage

    def changed(document, path, context, scope):
        if mutation == "scope":
            scope = g._PrivateStage()
        elif mutation == "path":
            path = "other.json"
        else:
            document = dict(document, artifact_id="other")
        return original(document, path, context, scope)

    monkeypatch.setattr(g, "_write_private_stage", changed)
    with pytest.raises(c.ContractError, match="private stage"):
        fixture.run()
    assert not (fixture.root / ".generation/attempt-00000/ready.json").exists()


@pytest.mark.parametrize("mutation", ["stage", "ordinal", "entry"])
def test_private_stage_refuses_wrong_slot_before_io_or_draw(tmp_path, monkeypatch, mutation):
    fixture = campaign_fixture(tmp_path)
    original = g._stage_campaign_unit
    checked = []

    def changed(context, protocol_ref, stage, slot, entry, make_unit, *, ordinal):
        if mutation == "stage":
            stage = stage.parent / "other-artifacts"
        elif mutation == "ordinal":
            ordinal += 1
        else:
            entry = dict(entry, slot=dict(entry["slot"], unit=-1))
        before = set(stage.rglob("*")) if stage.exists() else set()
        try:
            return original(context, protocol_ref, stage, slot, entry, make_unit, ordinal=ordinal)
        finally:
            assert (set(stage.rglob("*")) if stage.exists() else set()) == before
            assert fixture.draws == []
            checked.append(True)

    monkeypatch.setattr(g, "_stage_campaign_unit", changed)
    with pytest.raises(c.ContractError, match="private stage differs"):
        fixture.run()
    assert checked == [True]


def test_private_stage_rejects_rehashed_foreign_source_reference(tmp_path, monkeypatch):
    fixture = campaign_fixture(tmp_path)
    original = g.stream.stream_document

    def changed(kind, *args, **kwargs):
        document = original(kind, *args, **kwargs)
        if kind == g.stream.FRAME:
            document["payload"]["source_ref"]["sha256"] = "0" * 64
            document["content_sha256"] = c.content_digest(document)
        return document

    monkeypatch.setattr(g.stream, "stream_document", changed)
    with pytest.raises(c.ContractError):
        fixture.run()
    assert not (fixture.root / ".generation/attempt-00000/ready.json").exists()


def test_direct_output_campaign_and_no_redraw(tmp_path, monkeypatch):
    import sys
    original = GenerationBudget3
    monkeypatch.setattr(sys.modules[__name__], "GenerationBudget3",
                        lambda *a, **kw: original(*a, **kw, direct_output=True))
    slots = (g.SourceSlot("N01", 0, "train", 0), g.SourceSlot("N12", 5, "train", 0))
    fixture = campaign_fixture(tmp_path, slots=slots, frontier_inplace=True)
    result = fixture.run()
    assert result["complete"] and result["frame_count"] == 33
    assert fixture.draws == [0, 1]
    assert not list((fixture.root / ".generation").glob("attempt-*/artifacts"))
    assert len(list((fixture.root / slots[1].source_id).glob("*.json"))) == 33
    assert fixture.run() == result and fixture.draws == [0, 1]
    assert all(b.opened_count == b.closed_count for b in fixture.budgets)


def test_direct_output_interruption_preserves_partial_and_refuses_redraw(tmp_path, monkeypatch):
    import sys
    original = GenerationBudget3
    monkeypatch.setattr(sys.modules[__name__], "GenerationBudget3",
                        lambda *a, **kw: original(*a, **kw, direct_output=True))
    fixture = campaign_fixture(tmp_path, frontier_inplace=True)
    write = g._write_private_stage

    def interrupted(*args, **kwargs):
        write(*args, **kwargs)
        raise OSError("excluded interruption after direct output")

    with monkeypatch.context() as patch:
        patch.setattr(g, "_write_private_stage", interrupted)
        with pytest.raises(OSError, match="excluded interruption"):
            fixture.run()
    assert fixture.draws == [0]
    assert list((fixture.root / "N01-r0-train-u00").glob("*.json"))
    with pytest.raises(c.ContractError, match="redraw refused"):
        fixture.run()
    assert fixture.draws == [0]
    assert all(b.opened_count == b.closed_count for b in fixture.budgets)


@pytest.mark.parametrize("boundary", ["created", "flushed", "directed"])
def test_direct_output_boundary_failure_never_redraws(tmp_path, monkeypatch, boundary):
    import sys
    from pipeline.learned_comparison.generation_storage_windows import WriteTransaction
    original = GenerationBudget3
    monkeypatch.setattr(sys.modules[__name__], "GenerationBudget3",
                        lambda *a, **kw: original(*a, **kw, direct_output=True))
    fixture = campaign_fixture(tmp_path, frontier_inplace=True)
    hook = getattr(WriteTransaction, boundary)

    def interrupted(self, *args):
        value = hook(self, *args)
        if self.publication == "direct":
            if boundary == "created":
                args[1].write(b"bad")
                args[1].flush()
            raise OSError("injected direct boundary")
        return value

    with monkeypatch.context() as patch:
        patch.setattr(WriteTransaction, boundary, interrupted)
        with pytest.raises(OSError, match="injected direct boundary"):
            fixture.run()
    assert fixture.draws == [0]
    assert not (fixture.root / ".generation/attempt-00000/ready.json").exists()
    with pytest.raises(c.ContractError, match="redraw refused"):
        fixture.run()
    assert fixture.draws == [0]
    assert all(b.opened_count == b.closed_count for b in fixture.budgets)


def test_direct_ready_without_frontier_anchor_never_redraws(tmp_path, monkeypatch):
    import sys
    original = GenerationBudget3
    monkeypatch.setattr(sys.modules[__name__], "GenerationBudget3",
                        lambda *a, **kw: original(*a, **kw, direct_output=True,
                                                 sharded_journal=True, packed_output=True))
    fixture = campaign_fixture(tmp_path, slots=(g.SourceSlot("N01", 0, "train", 0),), frontier_inplace=True)
    write = g._write_campaign_ready
    def interrupted(path, raw):
        write(path, raw)
        raise OSError("excluded interruption before anchor")
    with monkeypatch.context() as patch:
        patch.setattr(g, "_write_campaign_ready", interrupted)
        with pytest.raises(OSError, match="before anchor"):
            fixture.run()
    assert fixture.draws == [0]
    assert (fixture.root / ".generation/bucket-000/00000.json").is_file()
    assert c.strict_loads(fixture.frontier.read_bytes())["attempt"]["ready_sha256"] is None
    with pytest.raises(c.ContractError, match="redraw refused"):
        fixture.run()
    assert fixture.draws == [0]


def test_sharded_direct_journal_reuses_ready_row_without_redraw(tmp_path, monkeypatch):
    import sys
    original = GenerationBudget3
    monkeypatch.setattr(sys.modules[__name__], "GenerationBudget3",
                        lambda *a, **kw: original(*a, **kw, direct_output=True, sharded_journal=True))
    slots = (g.SourceSlot("N01", 0, "train", 0), g.SourceSlot("N12", 5, "train", 0))
    fixture = campaign_fixture(tmp_path, slots=slots, frontier_inplace=True)
    result = fixture.run()
    journal = fixture.root / ".generation"
    bucket = journal / "bucket-000"
    assert result["complete"] and fixture.draws == [0, 1]
    assert (bucket / "00000.json").is_file()
    assert (bucket / "00001.json").is_file()
    assert not list(bucket.glob("attempt-*/ready.json"))
    assert not list(bucket.glob("attempt-*/publish.json"))
    assert fixture.run() == result and fixture.draws == [0, 1]
    assert all(b.opened_count == b.closed_count for b in fixture.budgets)
    monkeypatch.setattr(g.storage, "active", lambda: fixture.budgets[-1])
    assert g._campaign_row(journal, 64) == journal / "bucket-001" / "00064.json"


def test_sharded_journal_rejects_foreign_bucket_and_interruption(tmp_path, monkeypatch):
    import sys
    original = GenerationBudget3
    monkeypatch.setattr(sys.modules[__name__], "GenerationBudget3",
                        lambda *a, **kw: original(*a, **kw, direct_output=True, sharded_journal=True))
    fixture = campaign_fixture(tmp_path, frontier_inplace=True)
    write = g._write_private_stage

    def interrupted(*args, **kwargs):
        write(*args, **kwargs)
        raise OSError("excluded sharded interruption")

    with monkeypatch.context() as patch:
        patch.setattr(g, "_write_private_stage", interrupted)
        with pytest.raises(OSError, match="excluded sharded interruption"):
            fixture.run()
    assert fixture.draws == [0]
    with pytest.raises(c.ContractError, match="redraw refused"):
        fixture.run()
    assert fixture.draws == [0]


def test_sharded_journal_rejects_foreign_bucket(tmp_path, monkeypatch):
    import sys
    original = GenerationBudget3
    monkeypatch.setattr(sys.modules[__name__], "GenerationBudget3",
                        lambda *a, **kw: original(*a, **kw, direct_output=True, sharded_journal=True))
    fixture = campaign_fixture(tmp_path, frontier_inplace=True)
    fixture.run()
    (fixture.root / ".generation" / "bucket-999").mkdir()
    with pytest.raises(c.ContractError, match="unauthorized bucket"):
        fixture.run()
    assert fixture.draws == [0]


@pytest.mark.parametrize("mutation", ["missing", "changed", "extra"])
def test_sharded_resume_refuses_modified_committed_intent(tmp_path, monkeypatch, mutation):
    import sys
    original = GenerationBudget3
    monkeypatch.setattr(sys.modules[__name__], "GenerationBudget3",
                        lambda *a, **kw: original(*a, **kw, direct_output=True, sharded_journal=True))
    fixture = campaign_fixture(tmp_path, frontier_inplace=True)
    fixture.run()
    attempt = fixture.root / ".generation/bucket-000/attempt-00000"
    intent = attempt / "intent.json"
    if mutation == "missing":
        intent.unlink()
    elif mutation == "changed":
        intent.write_bytes(b"changed")
    else:
        (attempt / "extra.json").write_bytes(b"extra")
    with pytest.raises(c.ContractError, match="intent|inventory"):
        fixture.run()
    assert fixture.draws == [0]


def test_sharded_directory_creation_holds_original_identity(tmp_path, monkeypatch):
    root = tmp_path / "artifacts"
    root.mkdir()
    gov = tmp_path / "governance"
    gov.mkdir()
    frontier = gov / "frontier.json"
    frontier.write_bytes(frontier_bytes())
    frontier.with_name(frontier.name + ".lease").write_bytes(b"lease")
    budget = GenerationBudget3([root], output=root, protected=[], frontier=frontier,
                               frontier_inplace=True, direct_output=True, sharded_journal=True)
    create = budget.native.create_directory
    target = root / "owned"
    observed = []

    def intercept(parent, name):
        handle = create(parent, name)
        observed.append(budget.native.ident(handle))
        with pytest.raises(OSError):
            target.rename(root / "substitute")
        return handle

    monkeypatch.setattr(budget.native, "create_directory", intercept)
    with budget.scope():
        g._durable_directory(target)
        assert budget.records[target].identity == observed[0]
        budget.check()
    assert target.is_dir()
    assert budget.opened_count == budget.closed_count


def test_packed_campaign_preserves_logical_bytes_and_refuses_tampering(tmp_path, monkeypatch):
    import sys
    from pipeline.learned_comparison import packed_sources as packs
    original = GenerationBudget3
    monkeypatch.setattr(sys.modules[__name__], "GenerationBudget3",
                        lambda *a, **kw: original(*a, **kw, direct_output=True,
                                                 sharded_journal=True, packed_output=True))
    slots = (g.SourceSlot("N01", 0, "train", 0), g.SourceSlot("N12", 5, "train", 0))
    fixture = campaign_fixture(tmp_path, slots=slots, frontier_inplace=True)
    assert fixture.run()["complete"] and fixture.draws == [0, 1]
    assert not (fixture.root / slots[0].source_id).exists()
    row = c.strict_loads((fixture.root / ".generation/bucket-000/00000.json").read_bytes())
    result = row["result"]
    refs = (result["source"], *result["frames"])
    records = packs.load(fixture.root, slots[0].source_id, result["pack"], refs)
    assert list(records) == [r["path"] for r in refs]
    assert all(c.digest(records[r["path"]]) == r["sha256"] for r in refs)
    assert fixture.run()["complete"] and fixture.draws == [0, 1]
    path = fixture.root / result["pack"]["path"]
    path.write_bytes(path.read_bytes() + b"corruption")
    with pytest.raises(c.ContractError, match="pack byte identity"):
        fixture.run()
    assert fixture.draws == [0, 1]
