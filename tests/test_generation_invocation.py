"""One-use invocation controls use excluded entropy, never issue scientific I1."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
import os
import pytest
from pipeline.learned_comparison import generator as g
from pipeline.learned_comparison import contracts as c
from pipeline.learned_comparison.generation_storage_windows import GenerationBudget3
from test_learned_generator import _fixture_context

pytestmark=pytest.mark.skipif(os.name!='nt',reason='actual NTFS source custody')

@contextmanager
def invocation(tmp_path, callback=None, checker=lambda:None):
    slot=g.SourceSlot('N01',0,'train',0)
    expected=g.generate_fixture_unit(slot)
    root=tmp_path/'artifacts'; gov=tmp_path/'gov';gov.mkdir()
    context,protocol=_fixture_context(root,expected)
    entry=g._campaign_entry({},slot)[0]
    plan=c.digest(c.canonical_bytes({'excluded':entry}))
    intent=c.canonical_bytes(dict(plan_sha256=plan,ordinal=0,predecessor=None,**entry))
    frontier=gov/'frontier.json'
    front=c.canonical_bytes(dict(schema=g._CAMPAIGN_FRONTIER,plan_sha256=plan,next=0,last_sha256=None,
                               attempt=dict(ordinal=0,intent_sha256=c.digest(intent),ready_sha256=None)))
    frontier.write_bytes(front)
    frontier.with_name('frontier.json.lease').write_bytes(b'excluded direct-scope lease')
    budget=GenerationBudget3([root],output=root,protected=[gov],frontier=frontier)
    with budget.scope():
        intent_path=root/'intent.json';g._durable_write(intent_path,intent)
        with g._fixture_invocation(callback or (lambda:g.generate_fixture_unit(slot)),checker,
                                   context=context,slot=slot,ordinal=0,entry=entry,plan_sha256=plan,
                                   deadline=monotonic()+30) as issued:
            g._arm_invocation(issued,intent_path,intent,front)
            yield SimpleNamespace(slot=slot,expected=expected,context=context,protocol=protocol,root=root,
                                  budget=budget,issued=issued)


def test_adversarial_direct_private_scientific_entry_refuses_before_claim_rng(monkeypatch):
    claims=[];rng=[]
    monkeypatch.setattr(g,'claim_generator_draw',lambda *a,**k:claims.append(True))
    def forbidden(*args,**kwargs):
        rng.append(True)
        raise c.ContractError('actual RNG observer reached')
    monkeypatch.setattr(g,'_rng',forbidden)
    context=SimpleNamespace(generator_sha256=g.generator_sha256())
    with pytest.raises(c.ContractError):
        g._construct_unit(g.SourceSlot('N01',0,'train',0),fixture=False,authority=object(),context=context,protocol_ref={})
    assert claims==rng==[]


def test_actual_fixture_runner_observes_return_and_common_predraw_without_deadlock(tmp_path):
    with invocation(tmp_path) as f:
        reasons=[];original=f.budget._audit
        def observe(reason):
            reasons.append(reason)
            assert not f.budget._construction_lock.locked()
            return original(reason)
        f.budget._audit=observe
        unit=g._run_invocation(f.issued,f.slot,0)
        assert unit.numeric_identity()==f.expected.numeric_identity()
        assert reasons==['pre-draw']
        assert not f.budget._lock.locked() and not f.budget._construction_lock.locked()


@pytest.mark.parametrize('substitution',['prebuilt','copy','mutate','missing','double'])
def test_adversarial_actual_callback_return_cannot_substitute_constructed_unit(tmp_path,substitution):
    slot=g.SourceSlot('N01',0,'train',0)
    prebuilt=g.generate_fixture_unit(slot)
    def callback():
        if substitution=='prebuilt':return prebuilt
        unit=g.generate_fixture_unit(slot)
        if substitution=='copy':return replace(unit)
        if substitution=='mutate':unit.static['n']=999
        if substitution=='missing':return None
        if substitution=='double':g.generate_fixture_unit(slot)
        return unit
    with pytest.raises(c.ContractError):
        with invocation(tmp_path,callback) as f:
            g._run_invocation(f.issued,f.slot,0)
    assert f.budget.failure is not None


def test_adversarial_invalid_control_refuses_before_callback(tmp_path):
    calls=[]
    def callback():calls.append(True)
    def invalid():raise c.ContractError('excluded expired control')
    with pytest.raises(c.ContractError):
        with invocation(tmp_path,callback,invalid) as f:
            g._run_invocation(f.issued,f.slot,0)
    assert calls==[]


def test_actual_accounted_campaign_trace_preserves_acceptance_and_no_redraw(tmp_path,monkeypatch):
    from test_generation_storage_windows import campaign_fixture
    f=campaign_fixture(tmp_path)
    observed=[];original=GenerationBudget3._audit
    def trace(budget,reason):
        observed.append(reason)
        return original(budget,reason)
    monkeypatch.setattr(GenerationBudget3,'_audit',trace)
    result=f.run()
    assert result['complete'] and f.draws==[0]
    assert observed==['admission','pre-draw','pre-ready-publication','pre-publication',
                     'pre-completed-frontier','pre-cleanup','post-cleanup','final']
    observed.clear()
    assert f.run()==result and f.draws==[0]
    assert observed==['admission','final']


def guardian_harness(tmp_path,monkeypatch,action):
    """Actual dispatcher/guardian; owned-job and boot-held identity are EXCLUDED harness substitutes."""
    import runpy,sys,subprocess,time
    from hashlib import sha256
    product=Path(__file__).resolve().parents[1]
    execute=runpy.run_path(str(product/'environments/method-extension-scientific/verify.py'))['dispatch_registered']
    namespace=execute.__globals__
    monkeypatch.setitem(namespace,'require_owned_job',lambda:None)
    root=tmp_path/'worker-artifacts';root.mkdir()
    gov=tmp_path/'governance';gov.mkdir();run=tmp_path/'markers';run.mkdir()
    profile='a'*64;slot=g.SourceSlot('N01',0,'train',0)
    entry,request,slot_policy=g._campaign_entry({},slot)
    def put(name,value):
        raw=c.canonical_bytes(value);(gov/name).write_bytes(raw)
        return dict(path=name,sha256=c.digest(raw))
    plan=put('plan.json',dict(schema=g._CAMPAIGN_PLAN,profile_sha256=profile,entries=[entry]))
    frontier=put('frontier.json',dict(schema=g._CAMPAIGN_FRONTIER,plan_sha256=plan['sha256'],next=0))
    raw=c.canonical_bytes(dict(schema=g._CAMPAIGN_REQUEST,plan_sha256=plan['sha256']))
    policy=c.canonical_bytes(dict(schema=g._CAMPAIGN_POLICY,approval=dict(root=str(gov)),plan=plan,
                                 frontier=frontier,end=1,max_wall_seconds=60))
    args=SimpleNamespace(source=product,campaign=True,expected_profile_sha256=profile,
                         expected_request_sha256=c.digest(raw),run=run)
    stamp=dict(source_head=subprocess.check_output(['git','-C',str(product),'rev-parse','HEAD'],text=True).strip())
    held=SimpleNamespace(identify=lambda path:('source','data-pipeline/pipeline/learned_comparison/generator.py',path))
    (run/'slot-00000-ack.json').write_bytes(c.canonical_bytes(dict(ordinal=0,request_sha256=c.digest(request),
                                                       deadline_monotonic_ns=time.monotonic_ns()+29*10**9)))
    budget=GenerationBudget3([root],output=root,protected=[gov,run])
    def dispatch(received,custody):
        assert received==raw
        worker=sys.modules['softqp_runtime_custody']
        callback=lambda:None
        with worker.activate_generator_slot(custody,request_sha256=c.digest(raw),source_file=g._GENERATOR_FILE,
                                             slot_request=request,slot_policy=slot_policy,ordinal=0) as child:
            arguments=dict(request_sha256=c.digest(request),source_file=g._GENERATOR_FILE,profile_sha256=profile,
                           ordinal=0,plan_sha256=plan['sha256'],slot=g._slot_key(slot),callback=callback,
                           budget=budget,scope_epoch=budget._scope_epoch)
            action(worker,child,arguments)
        return dict(excluded_guardian_harness=True)
    monkeypatch.setattr(g,'dispatch_registered_campaign',dispatch)
    with budget.scope():
        result=execute(args,stamp,held,raw,policy,[])
    assert 'softqp_runtime_custody' not in sys.modules
    assert budget.opened_count==budget.closed_count
    return result


def test_actual_guardian_issued_binding_uses_own_ordinal(tmp_path,monkeypatch):
    def action(worker,child,args):
        token=worker.bind_source_construction(child,**args)
        check={name:args[name] for name in ('callback','budget','scope_epoch','ordinal','slot')}
        first=worker.check_source_construction(token,phase='check',**check)
        assert first==worker.check_source_construction(token,phase='check',**check)
        for phase in ('arm','enter','attempt','audit','constructed','finish'):
            assert worker.check_source_construction(token,phase=phase,**check)==first
        worker.check_source_construction(token,phase='close',**check)
    assert guardian_harness(tmp_path,monkeypatch,action)['excluded_guardian_harness']


@pytest.mark.parametrize('attack',['ordinal','second-bind','phase','callback','closed','caught-forged'])
def test_adversarial_actual_guardian_control_errors_are_sticky(tmp_path,monkeypatch,attack):
    def action(worker,child,args):
        if attack=='ordinal':
            worker.bind_source_construction(child,**{**args,'ordinal':1})
            return
        token=worker.bind_source_construction(child,**args)
        check={name:args[name] for name in ('callback','budget','scope_epoch','ordinal','slot')}
        if attack=='second-bind':worker.bind_source_construction(child,**args)
        if attack=='phase':worker.check_source_construction(token,phase='audit',**check)
        if attack=='callback':worker.check_source_construction(token,phase='check',**{**check,'callback':lambda:None})
        if attack=='closed':
            worker.check_source_construction(token,phase='close',**check)
            worker.check_source_construction(token,phase='check',**check)
        if attack=='caught-forged':
            with pytest.raises(ValueError):worker.check_source_construction(object(),phase='check',**check)
            # Catching the invalid token cannot let the enclosing slot succeed.
    with pytest.raises(ValueError):guardian_harness(tmp_path,monkeypatch,action)


def test_excluded_actual_authority_adapter_binds_and_retires_guardian_token(tmp_path,monkeypatch):
    from pipeline.learned_comparison import authority as a
    def action(worker,child,args):
        holder=a.I1Authority();context=object();protocol={'fixture':'EXCLUDED adapter harness'}
        policy=worker.read_active_policy(child,operation='generate-source',request_sha256=args['request_sha256'],
                                        source_file=g._GENERATOR_FILE,profile_sha256=args['profile_sha256'])
        scope=a._GeneratorWorkerScope(child,args['request_sha256'],c.digest(policy),args['slot'])
        fake=SimpleNamespace(trust=SimpleNamespace(fixture_only=False),generator_scope=scope,
                             runtime={'profile_sha256':args['profile_sha256']})
        monkeypatch.setattr(a,'_ISSUED',{holder:fake})
        # Explicitly substitutes approval for an API harness, NEVER actual I1.
        monkeypatch.setattr(a,'require_i1',lambda authority,*p,**k:c.ensure(authority is holder,'foreign harness holder'))
        monkeypatch.setattr(a,'_campaign_worker',lambda:worker)
        issued=a.issue_source_invocation(holder,context=context,protocol_ref=protocol,callback=args['callback'],
                    budget=args['budget'],ordinal=0,slot=args['slot'],plan_sha256=args['plan_sha256'])
        bound=a.check_source_invocation(issued)
        assert bound.callback is args['callback'] and bound.protocol_ref==protocol
        for phase in ('arm','enter','attempt','audit','constructed','finish'):
            assert a.check_source_invocation(issued,phase=phase) is bound
        a.close_source_invocation(issued)
        assert issued not in a._SOURCE_INVOCATIONS
    assert guardian_harness(tmp_path,monkeypatch,action)['excluded_guardian_harness']


def test_adversarial_distant_mutation_enters_callback_but_not_actual_rng_or_claim(tmp_path,monkeypatch):
    entered=[];rng=[];claims=[]
    def callback():
        entered.append(True)
        return g.generate_fixture_unit(g.SourceSlot('N01',0,'train',0))
    with pytest.raises(c.ContractError):
        with invocation(tmp_path,callback) as f:
            monkeypatch.setattr(g,'_rng',lambda *a,**k:rng.append(True))
            monkeypatch.setattr(g,'claim_generator_draw',lambda *a,**k:claims.append(True))
            Path(str(f.root/f.protocol['path'])+':foreign').write_bytes(b'excluded foreign ADS')
            g._run_invocation(f.issued,f.slot,0)
    assert entered==[True] and rng==claims==[]


def test_adversarial_caught_first_constructor_failure_cannot_enable_second_rng(tmp_path,monkeypatch):
    rng=[];original=g._rng
    def callback():
        try:g.generate_fixture_unit(g.SourceSlot('N01',0,'train',0))
        except c.ContractError:pass
        return g.generate_fixture_unit(g.SourceSlot('N01',0,'train',0))
    with pytest.raises(c.ContractError):
        with invocation(tmp_path,callback) as f:
            def observe(*args,**kwargs):rng.append(True);return original(*args,**kwargs)
            monkeypatch.setattr(g,'_rng',observe)
            monkeypatch.setattr(g,'_scalar',lambda *args:(_ for _ in ()).throw(c.ContractError('excluded first math failure')))
            g._run_invocation(f.issued,f.slot,0)
    assert len(rng)==3  # first excluded construction only; no second factory/RNG entry


@pytest.mark.parametrize('bad',['slot','ordinal','bool'])
def test_adversarial_wrong_controls_refuse_before_callback(tmp_path,bad):
    entered=[]
    with pytest.raises(c.ContractError):
        with invocation(tmp_path,lambda:entered.append(True)) as f:
            g._run_invocation(f.issued,replace(f.slot,unit=1) if bad=='slot' else f.slot,
                              False if bad=='bool' else 1 if bad=='ordinal' else 0)
    assert entered==[]


def test_adversarial_stale_constructor_context_cannot_reuse_consumed_attempt(tmp_path):
    from contextvars import copy_context
    saved=[]
    def callback():
        unit=g.generate_fixture_unit(g.SourceSlot('N01',0,'train',0))
        saved.append(copy_context())
        return unit
    with pytest.raises(c.ContractError):
        with invocation(tmp_path,callback) as f:
            g._run_invocation(f.issued,f.slot,0)
            with pytest.raises(c.ContractError):saved[0].run(g.generate_fixture_unit,f.slot)


@pytest.mark.parametrize('attack',['second','write'])
def test_adversarial_concurrent_invocation_or_writer_poison_without_deadlock(tmp_path,attack):
    from contextvars import copy_context
    import threading
    entered=threading.Event();release=threading.Event();errors=[]
    def callback():
        entered.set()
        assert release.wait(3)
        return g.generate_fixture_unit(g.SourceSlot('N01',0,'train',0))
    with pytest.raises(c.ContractError):
        with invocation(tmp_path,callback) as f:
            copied=copy_context()
            def run():
                try:copied.run(g._run_invocation,f.issued,f.slot,0)
                except BaseException as error:errors.append(error)
            worker=threading.Thread(target=run)
            worker.start()
            try:
                assert entered.wait(3)
                with pytest.raises(c.ContractError):
                    if attack=='second':g._run_invocation(f.issued,f.slot,0)
                    else:g._durable_write(f.root/'forbidden',b'x')
            finally:
                release.set();worker.join(3)
            assert not worker.is_alive() and errors and not (f.root/'forbidden').exists()
            assert not f.budget._lock.locked() and not f.budget._construction_lock.locked()


def test_adversarial_policy3_resumed_ready_never_arms_or_draws_again(tmp_path,monkeypatch):
    from test_generation_storage_windows import campaign_fixture
    f=campaign_fixture(tmp_path)
    write=g._durable_write
    def stop(path,raw,**kwargs):
        if path==f.root/'.generation/00000.json':raise OSError('excluded stop before completion')
        return write(path,raw,**kwargs)
    with monkeypatch.context() as scoped:
        scoped.setattr(g,'_durable_write',stop)
        with pytest.raises(OSError):f.run()
    assert f.draws==[0]
    before=c.strict_loads(f.frontier.read_bytes())
    assert before['next']==0 and before['attempt']['ready_sha256']
    reasons=[];original=GenerationBudget3._audit
    def trace(budget,reason):reasons.append(reason);return original(budget,reason)
    monkeypatch.setattr(GenerationBudget3,'_audit',trace)
    assert f.run()['complete'] and f.draws==[0]
    assert reasons==['admission','resume-ready','pre-publication','pre-completed-frontier','pre-cleanup','post-cleanup','final']


def test_adversarial_actual_guardian_deadline_expiry_refuses_live_token(tmp_path,monkeypatch):
    def action(worker,child,args):
        token=worker.bind_source_construction(child,**args)
        check={name:args[name] for name in ('callback','budget','scope_epoch','ordinal','slot')}
        receipt=worker.check_source_construction(token,phase='check',**check)
        actual=worker.check_source_construction.__globals__['time']
        fake=SimpleNamespace(monotonic_ns=lambda:receipt[-1]+1,monotonic=actual.monotonic,sleep=actual.sleep)
        monkeypatch.setitem(worker.check_source_construction.__globals__,'time',fake)
        worker.check_source_construction(token,phase='check',**check)
    with pytest.raises(ValueError,match='deadline'):guardian_harness(tmp_path,monkeypatch,action)
