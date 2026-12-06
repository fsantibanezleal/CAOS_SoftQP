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
