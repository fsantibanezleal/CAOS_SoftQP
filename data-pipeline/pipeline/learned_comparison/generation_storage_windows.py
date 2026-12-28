"""Policy3 Windows custody and reservations; no kernel-quota claim is made."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
import ctypes as C
from ctypes import wintypes as W
import hashlib
import os
from pathlib import Path
import struct
import sys
import threading
from time import monotonic
from weakref import WeakSet

from . import contracts as c
from . import phase_inputs as phase

LIMIT=8*2**30
INVALID=C.c_void_p(-1).value
_GENERATION_CENSUS=ContextVar('registered_generation_census',default=None)
_ISSUED_GENERATION_BINDINGS=WeakSet()


class _RegisteredCensus:
    def __init__(self,census,binding,profile_sha256,guardian,verify_live):
        self.census=census
        self.binding=binding
        self.profile_sha256=profile_sha256
        self.verify_live=verify_live
        self.guardian=guardian
        self.guardian_api={name:getattr(guardian,name) for name in (
            'check_source_construction','verify_active_worker','read_active_campaign_policy',
            'activate_generator_slot')}
        self.budget=None
        self.closed=False
        self.owner_thread=threading.get_ident()

    def bind_budget(self,budget):
        c.ensure(not self.closed and self.budget is None and type(budget) is GenerationBudget3,
                 'registered native census budget binding is invalid or replayed')
        self.budget=budget

    def check(self,budget):
        c.ensure(not self.closed and self.budget is budget and self.binding is self.census.binding
                 and not self.binding.closed and type(self.profile_sha256) is str
                 and len(self.profile_sha256)==64 and all(ch in '0123456789abcdef' for ch in self.profile_sha256)
                 and threading.get_ident()==self.owner_thread
                 and sys.modules.get('softqp_runtime_custody') is self.guardian
                 and all(getattr(self.guardian,name,None) is callback
                         for name,callback in self.guardian_api.items()),
                 'registered native census capability is stale')
        self.verify_live()
        self.binding.recheck_held()


@contextmanager
def registered_census_scope(census,binding,*,profile_sha256,guardian,verify_live):
    c.ensure(census is not None and getattr(census,'binding',None) is binding
             and type(profile_sha256) is str and len(profile_sha256)==64 and callable(verify_live)
             and not binding.closed and sys.modules.get('softqp_runtime_custody') is guardian
             and all(callable(getattr(guardian,name,None)) for name in (
                 'check_source_construction','verify_active_worker','read_active_campaign_policy',
                 'activate_generator_slot'))
             and binding not in _ISSUED_GENERATION_BINDINGS,
             'registered native census requires an unused profile binding and live guardian')
    _ISSUED_GENERATION_BINDINGS.add(binding)
    capability=_RegisteredCensus(census,binding,profile_sha256,guardian,verify_live)
    token=_GENERATION_CENSUS.set(capability)
    try:
        verify_live()
        binding.recheck()
        yield capability
    finally:
        capability.closed=True
        _GENERATION_CENSUS.reset(token)

class Standard(C.Structure):
    _fields_=[('allocation',C.c_longlong),('eof',C.c_longlong),('links',W.DWORD),('pending',C.c_ubyte),('directory',C.c_ubyte)]
class Basic(C.Structure):
    _fields_=[('creation',C.c_longlong),('access',C.c_longlong),('write',C.c_longlong),('change',C.c_longlong),('attrs',W.DWORD)]
class FileId(C.Structure):
    _fields_=[('volume',C.c_ulonglong),('id',C.c_ubyte*16)]

class UnicodeString(C.Structure):
    _fields_=[('length',W.USHORT),('maximum',W.USHORT),('buffer',W.LPWSTR)]

class ObjectAttributes(C.Structure):
    _fields_=[('length',W.ULONG),('root',W.HANDLE),('name',C.POINTER(UnicodeString)),
              ('attributes',W.ULONG),('security',C.c_void_p),('quality',C.c_void_p)]

class IoStatus(C.Structure):
    _fields_=[('status',C.c_void_p),('information',C.c_size_t)]

@dataclass(frozen=True)
class BorrowedLease:
    path: Path
    handle: int

@dataclass
class Held:
    path: Path
    handle: int
    directory: bool
    identity: tuple
    size: int
    basic: tuple
    sha256: str|None
    borrowed: bool=False

class Native:
    def __init__(self):
        c.ensure(os.name=='nt','policy3 requires actual Windows custody')
        self.k=C.WinDLL('kernel32',use_last_error=True)
        signatures={
            'CreateFileW':([W.LPCWSTR,W.DWORD,W.DWORD,C.c_void_p,W.DWORD,W.DWORD,W.HANDLE],W.HANDLE),
            'CloseHandle':([W.HANDLE],W.BOOL),
            'GetFileInformationByHandleEx':([W.HANDLE,C.c_int,C.c_void_p,W.DWORD],W.BOOL),
            'SetFileInformationByHandle':([W.HANDLE,C.c_int,C.c_void_p,W.DWORD],W.BOOL),
            'ReadFile':([W.HANDLE,C.c_void_p,W.DWORD,C.POINTER(W.DWORD),C.c_void_p],W.BOOL),
            'SetFilePointerEx':([W.HANDLE,C.c_longlong,C.POINTER(C.c_longlong),W.DWORD],W.BOOL),
            'WriteFile':([W.HANDLE,C.c_void_p,W.DWORD,C.POINTER(W.DWORD),C.c_void_p],W.BOOL),
            'SetEndOfFile':([W.HANDLE],W.BOOL),
            'FlushFileBuffers':([W.HANDLE],W.BOOL),
            'GetFinalPathNameByHandleW':([W.HANDLE,W.LPWSTR,W.DWORD,W.DWORD],W.DWORD),
        }
        for name,(args,result) in signatures.items():
            f=getattr(self.k,name)
            f.argtypes=args
            f.restype=result
        self.nt=C.WinDLL('ntdll')
        self.nt.NtCreateFile.argtypes=[C.POINTER(W.HANDLE),W.ULONG,C.POINTER(ObjectAttributes),
            C.POINTER(IoStatus),C.c_void_p,W.ULONG,W.ULONG,W.ULONG,W.ULONG,C.c_void_p,W.ULONG]
        self.nt.NtCreateFile.restype=C.c_long
        self.nt.RtlNtStatusToDosError.argtypes=[C.c_long]
        self.nt.RtlNtStatusToDosError.restype=W.ULONG
        self.queries=0
        self.buffer=C.create_string_buffer(256*1024)
    def require(self,ok,message):
        c.ensure(bool(ok),message+' (WinError '+str(C.get_last_error())+')')
    def query(self,handle,kind,value):
        self.queries+=1
        self.require(self.k.GetFileInformationByHandleEx(handle,kind,C.byref(value),C.sizeof(value)), 'generation custody metadata query failed')
        return value
    def opened(self,path,directory,*,delete=False):
        desired=(0x80010000 if delete else 0x81 if directory else 0x80000000)
        handle=self.k.CreateFileW(str(path),desired,3 if directory and not delete else 1,None,3,0x02200000,None)
        self.require(handle!=INVALID,'generation custody open failed')
        return handle
    def opened_control(self,path):
        handle=self.k.CreateFileW(str(path),0xC0000000,1,None,3,0x02200000,None)
        self.require(handle!=INVALID,'generation frontier custody open failed')
        return handle
    def create_directory(self,parent,name):
        c.ensure(type(name) is str and name not in ('','.','..') and not any(x in name for x in '\\/:'),
                 'generation directory leaf differs')
        text=C.create_unicode_buffer(name)
        length=len(name.encode('utf-16-le'))
        label=UnicodeString(length,length+2,C.cast(text,W.LPWSTR))
        attrs=ObjectAttributes(C.sizeof(ObjectAttributes),parent,C.pointer(label),0x40,None,None)
        status=IoStatus()
        handle=W.HANDLE()
        # FILE_CREATE, FILE_DIRECTORY_FILE, synchronous I/O, open reparse point.
        result=self.nt.NtCreateFile(C.byref(handle),0x100081,C.byref(attrs),C.byref(status),
                                    None,0x10,3,2,0x200021,None,0)
        if result<0:
            raise C.WinError(self.nt.RtlNtStatusToDosError(result))
        c.ensure(status.information==2,'generation directory was not newly created')
        return handle.value
    def create_file(self,parent,name):
        c.ensure(type(name) is str and name not in ('','.','..') and not any(x in name for x in '\\/:'),
                 'generation file leaf differs')
        text=C.create_unicode_buffer(name)
        length=len(name.encode('utf-16-le'))
        label=UnicodeString(length,length+2,C.cast(text,W.LPWSTR))
        attrs=ObjectAttributes(C.sizeof(ObjectAttributes),parent,C.pointer(label),0x40,None,None)
        status,handle=IoStatus(),W.HANDLE()
        # Create a new non-directory leaf relative to the held parent.
        result=self.nt.NtCreateFile(C.byref(handle),0xC0100000,C.byref(attrs),C.byref(status),
                                    None,0x80,1,2,0x200060,None,0)
        if result<0:
            raise C.WinError(self.nt.RtlNtStatusToDosError(result))
        if status.information!=2:
            self.close(handle.value)
            raise c.ContractError('generation file was not newly created')
        return handle.value
    def control_bytes(self,handle):
        old=C.c_longlong()
        self.require(self.k.SetFilePointerEx(handle,0,C.byref(old),1),'generation frontier position failed')
        try:
            self.require(self.k.SetFilePointerEx(handle,0,None,0),'generation frontier seek failed')
            buffer=C.create_string_buffer(8193)
            got=W.DWORD()
            self.require(self.k.ReadFile(handle,buffer,len(buffer),C.byref(got),None),'generation frontier read failed')
            c.ensure(got.value<=8192,'generation frontier exceeds bounded size')
            return buffer.raw[:got.value]
        finally:
            self.require(self.k.SetFilePointerEx(handle,old.value,None,0),'generation frontier position restore failed')
    def write_control(self,handle,raw):
        c.ensure(type(raw) is bytes and 0<len(raw)<=8192,'invalid generation frontier payload')
        self.require(self.k.SetFilePointerEx(handle,0,None,0),'generation frontier seek failed')
        written=W.DWORD()
        buffer=C.create_string_buffer(raw)
        self.require(self.k.WriteFile(handle,buffer,len(raw),C.byref(written),None),'generation frontier write failed')
        c.ensure(written.value==len(raw),'generation frontier write was partial')
        self.require(self.k.SetEndOfFile(handle),'generation frontier truncate failed')
        self.require(self.k.FlushFileBuffers(handle),'generation frontier flush failed')
    def close(self,handle):
        self.require(self.k.CloseHandle(handle),'generation custody close failed')
    def ident(self,handle):
        value=self.query(handle,18,FileId())
        return value.volume,int.from_bytes(bytes(value.id),'little')
    def basics(self,handle):
        v=self.query(handle,0,Basic())
        return v.creation,v.write,v.change,v.attrs
    def streams(self,handle,directory,size):
        self.queries+=1
        ok=self.k.GetFileInformationByHandleEx(handle,7,self.buffer,len(self.buffer))
        if not ok:
            c.ensure(directory and C.get_last_error()==38,'generation data stream query failed or truncated')
            return
        c.ensure(not directory,'generation directory named stream refused')
        offset=0
        names=[]
        while True:
            following,length,actual,allocated=struct.unpack_from('<IIqq',self.buffer,offset)
            c.ensure(length%2==0 and 0<=actual<=LIMIT and allocated>=0 and offset+24+length<=len(self.buffer),'malformed generation data stream')
            name=C.string_at(C.addressof(self.buffer)+offset+24,length).decode('utf-16-le','strict')
            names.append((name,actual))
            if not following:
                break
            c.ensure(following>=24+length and following%8==0 and offset+following+24<=len(self.buffer),'malformed generation stream offset')
            offset+=following
        c.ensure(names==[('::$DATA',size)],'generation named stream or EOF differs')
    def namespace(self,handle):
        result={}
        folded=set()
        kind=11
        while True:
            self.queries+=1
            if not self.k.GetFileInformationByHandleEx(handle,kind,self.buffer,len(self.buffer)):
                c.ensure(C.get_last_error()==18,'generation namespace query failed or truncated')
                return result
            kind=10
            offset=0
            while True:
                following=struct.unpack_from('<I',self.buffer,offset)[0]
                eof=struct.unpack_from('<q',self.buffer,offset+40)[0]
                attrs,length=struct.unpack_from('<II',self.buffer,offset+56)
                identity=struct.unpack_from('<Q',self.buffer,offset+96)[0]
                c.ensure(length%2==0 and offset+104+length<=len(self.buffer),'malformed generation namespace record')
                name=C.string_at(C.addressof(self.buffer)+offset+104,length).decode('utf-16-le','strict')
                if name not in ('.','..'):
                    c.ensure(name.casefold() not in folded and not attrs&0x400,'generation namespace alias or reparse')
                    folded.add(name.casefold())
                    result[name]=(identity,eof,attrs)
                if not following:
                    break
                c.ensure(following>=104+length and following%8==0 and offset+following+104<=len(self.buffer),'malformed generation namespace offset')
                offset+=following
    def hash(self,handle):
        old=C.c_longlong()
        self.require(self.k.SetFilePointerEx(handle,0,C.byref(old),1),'generation lease position unavailable')
        buffer=C.create_string_buffer(65536)
        got=W.DWORD()
        digest=hashlib.sha256()
        total=0
        try:
            self.require(self.k.SetFilePointerEx(handle,0,None,0),'generation custody seek failed')
            while True:
                self.require(self.k.ReadFile(handle,buffer,len(buffer),C.byref(got),None),'generation custody byte read failed')
                if not got.value:
                    break
                total+=got.value
                c.ensure(total<=LIMIT,'generation custody hash exceeds cap')
                digest.update(buffer.raw[:got.value])
            return digest.hexdigest()
        finally:
            self.require(self.k.SetFilePointerEx(handle,old.value,None,0),'generation lease position restore failed')
    def inspect(self,path,handle,directory,*,sha=None,links=1,borrowed=False):
        ident=self.ident(handle)
        s=self.query(handle,1,Standard())
        basic=self.basics(handle)
        c.ensure(not s.pending and bool(s.directory)==directory and not basic[3]&0x400,'generation object type/reparse/deletion differs')
        c.ensure(directory or s.links==links,'generation hardlinks refused')
        c.ensure(0<=s.eof<=LIMIT,'generation object EOF outside cap')
        self.streams(handle,directory,s.eof)
        if sha is not None:
            c.ensure(self.hash(handle)==sha,'generation intended payload SHA differs')
        return Held(path,handle,directory,ident,0 if directory else s.eof,basic,sha,borrowed)
    def held_path(self,handle):
        buffer=C.create_unicode_buffer(32768)
        count=self.k.GetFinalPathNameByHandleW(handle,buffer,len(buffer),0)
        c.ensure(0<count<len(buffer),'generation borrowed handle path unavailable')
        name=buffer.value
        if name.startswith('\\\\?\\'):
            name=name[4:]
        return Path(name)
    def delete(self,handle):
        yes=W.BOOL(True)
        self.require(self.k.SetFileInformationByHandle(handle,4,C.byref(yes),C.sizeof(yes)),'generation held-object deletion failed')

def _frontier_transition(previous,raw):
    def digest(value):
        return type(value) is str and len(value)==64 and all(ch in '0123456789abcdef' for ch in value)
    def parse(value):
        doc=c.strict_loads(value)
        c.ensure(type(doc) is dict and c.canonical_bytes(doc)==value
                 and set(doc)=={'schema','plan_sha256','next','last_sha256','attempt'}
                 and doc['schema']=='softqp.r4.generate-campaign-frontier/1'
                 and digest(doc['plan_sha256']) and type(doc['next']) is int and 0<=doc['next']<=5040
                 and (doc['last_sha256'] is None if doc['next']==0 else digest(doc['last_sha256'])),
                 'invalid generation frontier document')
        attempt=doc['attempt']
        if attempt is not None:
            c.ensure(type(attempt) is dict and set(attempt)=={'ordinal','intent_sha256','ready_sha256'}
                     and type(attempt['ordinal']) is int and attempt['ordinal']==doc['next']<5040
                     and digest(attempt['intent_sha256'])
                     and (attempt['ready_sha256'] is None or digest(attempt['ready_sha256'])),
                     'invalid generation frontier attempt')
        return doc
    old,new=parse(previous),parse(raw)
    a,b=old['attempt'],new['attempt']
    same=(old['plan_sha256']==new['plan_sha256'] and old['next']==new['next']
          and old['last_sha256']==new['last_sha256'])
    start=same and a is None and b is not None and b['ready_sha256'] is None
    ready=(same and a is not None and b is not None and a['ready_sha256'] is None
           and b['ready_sha256'] is not None and a['intent_sha256']==b['intent_sha256'])
    complete=(old['plan_sha256']==new['plan_sha256'] and a is not None and a['ready_sha256'] is not None
              and b is None and new['next']==old['next']+1 and digest(new['last_sha256']))
    c.ensure(start or ready or complete,'invalid generation frontier transition')


class GenerationBudget3:
    """Incremental owned writes plus complete admission/scientific-state barriers."""
    policy_version=3
    def __init__(self,roots,*,output,protected,frontier=None,limit=LIMIT,frontier_inplace=False,direct_output=False,
                 sharded_journal=False, packed_output=False):
        c.ensure(type(limit) is int and 0<limit<=LIMIT,'invalid generation artifact cap')
        raw=tuple(Path(p) for p in roots)
        forbidden=tuple(Path(p) for p in protected)
        c.ensure(raw and all(p.is_absolute() and '..' not in p.parts for p in raw),'generation quota requires exact absolute roots')
        c.ensure(not any(a.is_relative_to(b) or b.is_relative_to(a) for a in raw for b in forbidden),'generation quota overlaps protected roots')
        c.ensure(not any(a.is_relative_to(b) or b.is_relative_to(a) for n,a in enumerate(raw) for b in raw[n+1:]),'generation quota roots overlap')
        c.ensure(any(Path(output).is_relative_to(p) for p in raw),'generation quota omits output root')
        self.roots=tuple(phase._exact_directory(p) for p in raw)
        c.ensure(not any((p/'.git').exists() for r in self.roots for p in (r,*r.parents)),'generation quota cannot traverse a repository')
        self.output=Path(output)
        self.frontier=Path(frontier) if frontier is not None else None
        self.extra=() if self.frontier is None else (self.frontier,self.frontier.with_name(self.frontier.name+'.lease'))
        self.pending_frontier=None if self.frontier is None else self.frontier.with_name(self.frontier.name+'.pending')
        if self.frontier is not None:
            phase._exact_directory(self.frontier.parent)
            c.ensure(not any(self.frontier.is_relative_to(p) for p in self.roots),'generation frontier must be independently held')
        c.ensure(type(frontier_inplace) is bool and (not frontier_inplace or self.frontier is not None),
                 'invalid generation frontier mode')
        c.ensure(type(direct_output) is bool and (not direct_output or frontier_inplace),
                 'direct output requires held frontier custody')
        c.ensure(type(sharded_journal) is bool and (not sharded_journal or direct_output),
                 'sharded journal requires direct output')
        c.ensure(type(packed_output) is bool and (not packed_output or sharded_journal),
                 'packed output requires sharded journal')
        self.policy_version=7 if packed_output else 6 if sharded_journal else 5 if direct_output else 4 if frontier_inplace else 3
        self.limit=limit
        self.high_water=0
        self.total=0
        self.census_count=0
        self.census_seconds=0.0
        self.native_census_queries=0
        self._generation_census=_GENERATION_CENSUS.get()
        if self._generation_census is not None:
            self._generation_census.bind_budget(self)
        self.opened_count=0
        self.closed_count=0
        self.failure=None
        self.admitted=False
        self._scope_live=False
        self._scope_closed=False
        self._current_tx=None
        self._orphaned_holds=[]
        self._scope_epoch=object()
        self._construction_lock=threading.Lock()
        self._failure_lock=threading.Lock()
        self._construction_current=None
        self._audit_busy=False
        self._spent_intents=set()
        self.records={}
        self.identities=set()
        self.namespaces={}
        self._lock=threading.Lock()
        self.native=Native()
        self.transactions=0
    def _healthy(self):
        with self._failure_lock:
            c.ensure(self.failure is None,'generation storage already failed: '+str(self.failure))
    def _record_failure(self,error):
        message=str(error)
        with self._failure_lock:
            if self.failure is None:
                self.failure=message
    def _fail(self,error):
        self._record_failure(error)
        from .generation_validation_cache import fail_owner
        fail_owner(self)
    def _require_live(self):
        from . import generation_budget as storage
        c.ensure(self._scope_live and not self._scope_closed and self.admitted and storage.active() is self,
                 "generation storage requires live scope custody; closed inventory is historical only")
    def _require_tx(self,tx):
        try:
            self._healthy()
            self._require_live()
            c.ensure(type(tx) in (WriteTransaction,DirectoryTransaction) and tx.b is self
                     and self._current_tx is tx and self._lock.locked() and not tx.finished,
                     "scientific writer requires its current original transaction")
        except BaseException as error:
            self._fail(error)
            raise
    def _acquire(self,*,mutation=False):
        acquired=False
        try:
            self._healthy()
            self._require_live()
            with self._construction_lock:
                try:
                    self._healthy()
                    self._require_live()
                    c.ensure(not self._audit_busy,'overlapping generation reservation or audit refused')
                    c.ensure(not mutation or self._construction_current is None,
                             'owned mutation during source construction refused')
                    self._audit_busy=True
                except BaseException as error:
                    # Publish refusal BEFORE releasing the gate used by scope
                    # sealing; the exception handler cannot post a late poison.
                    self._record_failure(error)
                    raise
            if not self._lock.acquire(False):
                error=c.ContractError('overlapping generation reservation or audit refused')
                with self._construction_lock:
                    self._record_failure(error)
                    self._audit_busy=False
                raise error
            acquired=True
            self._healthy()
            self._require_live()
        except BaseException as error:
            if acquired:
                self._record_failure(error)
                self._release()
            self._fail(error)
            raise
    def _release(self):
        self._lock.release()
        with self._construction_lock:
            self._audit_busy=False
    def _enter_construction(self,invocation):
        self._healthy()
        self._require_live()
        with self._construction_lock:
            c.ensure(not self._audit_busy and self._construction_current is None,
                     'overlapping source construction refused')
            self._construction_current=invocation
    def _leave_construction(self,invocation):
        with self._construction_lock:
            c.ensure(self._construction_current is invocation,'source construction owner changed')
            self._construction_current=None
    def _bind_intent(self,invocation,intent_path,intent_raw,frontier_raw,identity):
        self._acquire()
        try:
            c.ensure(identity not in self._spent_intents and len(self._spent_intents)<5040,
                     'source intent already spent or inventory exceeded')
            for path,raw in ((Path(intent_path),intent_raw),(self.frontier,frontier_raw)):
                c.ensure(path in self.records and not self.records[path].directory,
                         'source control record lacks held custody')
                row=self.records[path]
                c.ensure(row.sha256==c.digest(raw),'source control record digest differs')
                now=self.native.inspect(path,row.handle,False,sha=row.sha256)
                c.ensure((now.identity,now.size,now.basic)==(row.identity,row.size,row.basic),
                         'source control record identity changed')
                self._parent(path)
            self._spent_intents.add(identity)
        except BaseException as error:
            self._fail(error)
            raise
        finally:
            self._release()
    def _cap(self,extra=0):
        value=self.total+extra
        self.high_water=max(self.high_water,value)
        c.ensure(value<=self.limit,'aggregate generation artifact disk budget exceeded')
        return value
    def _open(self,path,directory=False,*,borrowed=None,sha=None):
        c.ensure(len(self.records)<100000,"generation custody object bound exceeded")
        control=self.policy_version>=4 and path==self.frontier and borrowed is None
        h=(self.native.opened_control(path) if control else borrowed if borrowed is not None
           else self.native.opened(path,directory))
        if borrowed is None:
            self.opened_count+=1
        try:
            row=self.native.inspect(path,h,directory,sha=sha,borrowed=borrowed is not None)
            c.ensure(row.identity not in self.identities,'generation physical file alias')
            if control:
                c.ensure(os.path.normcase(str(self.native.held_path(h)))==os.path.normcase(str(path)),
                         'generation frontier handle path differs')
            if borrowed is not None:
                c.ensure(os.path.normcase(str(self.native.held_path(h)))==os.path.normcase(str(path)),'generation borrowed lease identity/path differs')
            if not directory and sha is None:
                row.sha256=self.native.hash(h)
            self.records[path]=row
            self.identities.add(row.identity)
            self.total+=row.size
            if directory:
                self.namespaces[path]=self.native.namespace(h)
            return row
        except BaseException:
            if borrowed is None:
                self.native.close(h)
                self.closed_count+=1
            raise
    def _drop(self,path):
        row=self.records.pop(path)
        self.identities.remove(row.identity)
        if not row.borrowed:
            self.native.close(row.handle)
            self.closed_count+=1
        self.total-=row.size
        self.namespaces.pop(path,None)
        return row
    def _admit(self,leases,scientific):
        c.ensure(not self.admitted,'generation budget cannot be readmitted')
        imported={Path(r.path):r.handle for r in leases}
        c.ensure(len(imported)==len(leases),'duplicate generation borrowed lease')
        if scientific:
            c.ensure(self.frontier is not None and set(imported)=={self.extra[1],self.output/'.generation.lease'},'scientific storage requires both actual exclusive leases')
        for root in self.roots:
            stack=[root]
            while stack:
                path=stack.pop()
                self._open(path,True)
                for entry in os.scandir(path):
                    child=Path(entry.path)
                    phase._path_stat(child)
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(child)
                    else:
                        self._open(child,borrowed=imported.get(child))
        for path in self.extra:
            self._open(path,borrowed=imported.get(path))
        c.ensure(set(imported)<=self.records.keys(),'generation imported lease lies outside declared accounting')
        self._cap()
        c.ensure(self.pending_frontier is None or not os.path.lexists(self.pending_frontier),'orphaned generation frontier pending file requires independent recovery')
        children={p:{} for p,r in self.records.items() if r.directory}
        for p,r in self.records.items():
            if p.parent in children:
                c.ensure(r.identity[1]<2**64,'unsupported generation native directory identity')
                children[p.parent][p.name]=(r.identity[1],r.size,r.basic[3])
        c.ensure(all(self.namespaces[p]==names for p,names in children.items()),'generation admission namespace has unaccounted identities')
        self.admitted=True
        self.check('admission')
    def _parent(self,path):
        c.ensure(path.is_absolute() and ".." not in path.parts,"generation target path is not exact")
        if path != self.frontier:
            owner=next((r for r in self.roots if path.is_relative_to(r)),None)
            c.ensure(owner is not None and path != owner,"generation write lies outside accounted roots")
            phase._path_parts(path.relative_to(owner).as_posix())
        c.ensure(path==self.frontier or any(path.is_relative_to(r) for r in self.roots),'generation write lies outside accounted roots')
        c.ensure(path.parent in self.records and self.records[path.parent].directory or path==self.frontier,'generation target parent lacks custody')
        if path!=self.frontier:
            self._namespace(path.parent)
    def _namespace(self,path):
        row=self.records[path]
        c.ensure(self.native.namespace(row.handle)==self.namespaces[path],'generation active parent namespace changed outside an owned write')
    def _refresh(self,parent,allowed,*,removed=()):
        if parent not in self.namespaces:
            return
        previous=self.namespaces[parent]
        actual=self.native.namespace(self.records[parent].handle)
        omitted=set(allowed)|set(removed)
        c.ensure({n:v for n,v in actual.items() if n not in omitted}=={n:v for n,v in previous.items() if n not in omitted},'generation namespace changed during an owned write')
        c.ensure(not any(n in actual for n in removed),'generation retired name still present')
        for name,identity in allowed.items():
            c.ensure(name in actual and actual[name][0]==identity[1] and identity[1]<2**64,'generation publication physical identity differs')
        basic=self.native.basics(self.records[parent].handle)
        old=self.records[parent].basic
        c.ensure((basic[0],basic[3])==(old[0],old[3]),'generation parent immutable metadata changed')
        self.records[parent].basic=basic
        self.namespaces[parent]=actual
    def check(self,reason='explicit'):
        self._acquire()
        try:
            value=self._audit(reason)
        finally:
            self._release()
        self._healthy()
        return value
    def _audit(self,reason):
        self._healthy()
        started=monotonic()
        try:
            c.ensure(self.admitted,'generation storage requires explicit scope admission')
            census=self._generation_census
            if census is None:
                for path,row in self.records.items():
                    now=self.native.inspect(path,row.handle,row.directory)
                    c.ensure((now.identity,now.size,now.basic)==(row.identity,row.size,row.basic),'generation held identity/metadata changed outside an owned write')
                    if row.directory:
                        self._namespace(path)
            else:
                census.check(self)
                observed=census.census.query_verified(tuple(self.records.values()),self.namespaces)
                census.check(self)
                c.ensure(observed['objects']==len(self.records)
                         and observed['directories']==len(self.namespaces),
                         'registered native census returned an incomplete observation')
                self.native_census_queries+=observed['queries']
            if self.pending_frontier is not None:
                c.ensure(not os.path.lexists(self.pending_frontier),'orphaned generation frontier pending file refused')
            value=self._cap()
            self._healthy()
            return value
        except BaseException as error:
            self._fail(error)
            raise
        finally:
            self.census_count+=1
            self.census_seconds+=monotonic()-started
    @contextmanager
    def scope(self,*,leases=(),scientific=False):
        from . import generation_budget as storage
        c.ensure(storage.active() is None,'nested generation budget refused')
        self._healthy()
        c.ensure(not self._scope_closed,"generation budget scope custody is already closed")
        token=storage._ACTIVE.set(self)
        self._scope_live=True
        try:
            self._admit(tuple(leases),scientific)
            from .generation_validation_cache import generation_scope
            with generation_scope(self):
                yield self
                self.check('final')
        except BaseException as error:
            self._fail(error)
            raise
        finally:
            original=sys.exception()
            close_errors=[]
            # Seal entry under the same short gate as native admission. Refusal
            # is already recorded there; no new live query may race teardown.
            with self._construction_lock:
                if self._audit_busy or self._construction_current is not None:
                    self._record_failure(c.ContractError("generation scope closed with an active operation"))
                self._scope_live=False
                self._scope_closed=True
                self._scope_epoch=None
            # Never hold the construction gate while acquiring the native lock.
            # Any operation that entered before sealing must retire first.
            with self._lock:
                seen=set()
                for row in [*self.records.values(),*self._orphaned_holds]:
                    if not row.borrowed and row.handle not in seen:
                        seen.add(row.handle)
                        try:
                            c.ensure(self.native.ident(row.handle)==row.identity,"generation closing handle identity changed")
                            self.native.close(row.handle)
                            self.closed_count+=1
                        except BaseException as error:
                            self._fail(error)
                            close_errors.append(error)
                self.records.clear()
                self.identities.clear()
                self.namespaces.clear()
                self._orphaned_holds.clear()
            self._construction_current=None
            self._spent_intents.clear()
            storage._ACTIVE.reset(token)
            if original is not None:
                for error in close_errors:
                    original.add_note("generation custody close also failed: "+str(error))
            elif close_errors:
                raise close_errors[0]
            else:
                self._healthy()
    @contextmanager
    def transaction(self,path,size,*,expected_sha256,publication,overwrite=False):
        self._acquire(mutation=True)
        tx=None
        try:
            self._healthy()
            c.ensure(self.admitted,'generation storage requires explicit scope admission')
            c.ensure(type(size) is int and size>=0 and type(expected_sha256) is str and len(expected_sha256)==64,'generation requires exact intended payload SHA')
            c.ensure(publication in ('move','link') or (publication=='direct' and self.policy_version>=5),
                     'unknown generation publication primitive')
            target=Path(path)
            self._parent(target)
            self._cap(size)
            c.ensure(overwrite or target not in self.records,'generation target already owned')
            tx=WriteTransaction(self,target,size,expected_sha256,publication,overwrite)
            self._current_tx=tx
            yield tx
            self._healthy()
            c.ensure(tx.finished,'generation writer did not complete custody lifecycle')
            self.transactions+=1
        except BaseException as error:
            self._fail(error)
            raise
        finally:
            self._finish_transaction(tx)
    def _finish_transaction(self,tx):
        original=sys.exception()
        close_error=None
        try:
            if tx is not None:
                try:
                    tx.close()
                except BaseException as error:
                    self._fail(error)
                    close_error=error
                    row=getattr(tx,"held",None)
                    if row is None and isinstance(tx,DirectoryTransaction) and tx.handle is not None:
                        row=Held(tx.pending,tx.handle,True,tx.identity,0,(),None)
                    if row is not None:
                        self._orphaned_holds.append(row)
        finally:
            self._current_tx=None
            self._release()
        if close_error is not None:
            if original is not None:
                original.add_note("generation transaction close also failed: "+str(close_error))
            else:
                raise close_error

    def read_frontier(self):
        self._healthy()
        self._require_live()
        c.ensure(self.policy_version>=4 and self.frontier in self.records,'generation frontier custody unavailable')
        row=self.records[self.frontier]
        raw=self.native.control_bytes(row.handle)
        c.ensure(c.digest(raw)==row.sha256,'generation frontier bytes changed')
        return raw
    def update_frontier(self,path,raw):
        # A torn write fails closed. Recovery still requires independent custody.
        self._acquire(mutation=True)
        try:
            self._healthy()
            c.ensure(self.policy_version>=4 and Path(path)==self.frontier and type(raw) is bytes
                     and 0<len(raw)<=8192,'invalid generation frontier update')
            row=self.records[self.frontier]
            now=self.native.inspect(self.frontier,row.handle,False,sha=row.sha256)
            c.ensure((now.identity,now.size,now.basic)==(row.identity,row.size,row.basic),
                     'generation frontier changed before update')
            previous=self.native.control_bytes(row.handle)
            c.ensure(c.digest(previous)==row.sha256,'generation frontier bytes changed before update')
            _frontier_transition(previous,raw)
            self._cap(max(0,len(raw)-row.size))
            self.native.write_control(row.handle,raw)
            updated=self.native.inspect(self.frontier,row.handle,False,sha=c.digest(raw))
            c.ensure(updated.identity==row.identity and updated.size==len(raw)
                     and os.path.normcase(str(self.native.held_path(row.handle)))==os.path.normcase(str(self.frontier)),
                     'generation frontier identity changed')
            self.total+=updated.size-row.size
            self.records[self.frontier]=updated
            self._cap()
        except BaseException as error:
            self._fail(error)
            raise
        finally:
            self._release()
    def _reacquire(self,tx):
        h=self.native.opened(tx.pending,False)
        self.opened_count+=1
        try:
            row=self.native.inspect(tx.pending,h,False,sha=tx.sha)
            c.ensure(row.identity==tx.identity,'generation pending physical identity changed across writer handoff')
            c.ensure(row.size==tx.size,'generation pending size differs')
            tx.held=row
        except BaseException:
            self.native.close(h)
            self.closed_count+=1
            raise
    def _delete_owned(self,path,row,*,links=1):
        h=self.native.opened(path,row.directory,delete=True)
        self.opened_count+=1
        try:
            now=self.native.inspect(path,h,row.directory,sha=row.sha256,links=links)
            c.ensure(now.identity==row.identity,'generation cleanup physical identity changed')
            if row.directory:
                c.ensure(not self.native.namespace(h),'generation cleanup directory is not empty')
            self.native.delete(h)
        finally:
            self.native.close(h)
            self.closed_count+=1
    def remove(self,paths):
        self._healthy()
        self.check('pre-cleanup')
        self._acquire(mutation=True)
        try:
            for path in paths:
                path=Path(path)
                self._parent(path)
                c.ensure(path in self.records and not self.records[path].directory,'generation cleanup lacks owned file')
                row=self._drop(path)
                self._delete_owned(path,row)
                self._refresh(path.parent,{},removed=(path.name,))
        except BaseException as error:
            self._fail(error)
            raise
        finally:
            self._release()
    def remove_directory(self,path):
        self._healthy()
        path=Path(path)
        self._parent(path)
        self._acquire(mutation=True)
        try:
            c.ensure(path in self.records and self.records[path].directory and not self.native.namespace(self.records[path].handle),'generation cleanup directory is not empty')
            row=self._drop(path)
            self._delete_owned(path,row)
            self._refresh(path.parent,{},removed=(path.name,))
        except BaseException as error:
            self._fail(error)
            raise
        finally:
            self._release()
    @contextmanager
    def directory(self,target):
        self._acquire(mutation=True)
        tx=None
        try:
            self._healthy()
            target=Path(target)
            self._parent(target)
            c.ensure(target not in self.records,'generation directory already owned')
            tx=DirectoryTransaction(self,target)
            self._current_tx=tx
            yield tx
            self._healthy()
            c.ensure(tx.finished,'generation directory lifecycle incomplete')
        except BaseException as error:
            self._fail(error)
            raise
        finally:
            self._finish_transaction(tx)

def _guarded_hook(method):
    @wraps(method)
    def guarded(self,*args,**kwargs):
        try:
            self.b._require_tx(self)
            return method(self,*args,**kwargs)
        except BaseException as error:
            self.b._fail(error)
            raise
    return guarded


class WriteTransaction:
    def __init__(self,b,target,size,sha,publication,overwrite):
        self.b=b
        self.target=target
        self.size=size
        self.sha=sha
        self.publication=publication
        self.overwrite=overwrite
        self.pending=None
        self.identity=None
        self.held=None
        self.finished=False
        self.flushed_ok=False
    @_guarded_hook
    def create_direct(self):
        import msvcrt
        c.ensure(self.publication=='direct' and self.pending is None and self.target.parent in self.b.records,
                 'generation direct file creation lacks parent custody')
        parent=self.b.records[self.target.parent].handle
        handle=self.b.native.create_file(parent,self.target.name)
        try:
            fd=msvcrt.open_osfhandle(handle,os.O_RDWR | os.O_BINARY)
        except BaseException:
            self.b.native.close(handle)
            raise
        try:
            file=os.fdopen(fd,'r+b',buffering=0)
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        try:
            self.created(self.target,file)
        except BaseException:
            file.close()
            raise
        return file
    @_guarded_hook
    def validate(self,target,raw,publication):
        self.b._healthy()
        c.ensure(Path(target)==self.target and len(raw)==self.size and hashlib.sha256(raw).hexdigest()==self.sha and publication==self.publication,'generation writer transaction differs from intended payload')
    @_guarded_hook
    def created(self,path,file):
        self.b._healthy()
        import msvcrt
        c.ensure(self.pending is None,'generation temporary already registered')
        path=Path(path)
        c.ensure(path.parent==self.target.parent and path not in self.b.records
                 and (path==self.target if self.publication=='direct' else path!=self.target),
                 'generation temporary path not newly owned')
        c.ensure(self.target!=self.b.frontier or path==self.b.pending_frontier,'generation frontier pending name differs')
        h=msvcrt.get_osfhandle(file.fileno())
        row=self.b.native.inspect(path,h,False)
        c.ensure(row.size==0,'generation creation hook ran after first byte')
        self.pending=path
        self.identity=row.identity
        self.b._refresh(path.parent,{path.name:self.identity})
    @_guarded_hook
    def flushed(self,file):
        self.b._healthy()
        import msvcrt
        c.ensure(self.pending is not None,'generation writer lacks original creation receipt')
        h=msvcrt.get_osfhandle(file.fileno())
        row=self.b.native.inspect(self.pending,h,False)
        c.ensure(row.identity==self.identity and row.size==self.size,'generation original writer identity/size differs')
        position=file.tell()
        file.seek(0)
        digest=hashlib.sha256()
        try:
            for raw in iter(lambda:file.read(65536),b''):
                digest.update(raw)
        finally:
            file.seek(position)
        c.ensure(digest.hexdigest()==self.sha,'generation original writer intended SHA differs')
        self.b._refresh(self.pending.parent,{self.pending.name:self.identity})
        self.flushed_ok=True
    @_guarded_hook
    def reacquire_pending(self):
        self.b._healthy()
        c.ensure(self.flushed_ok,'generation writer not verified before close')
        self.b._reacquire(self)

    @_guarded_hook
    def directed(self):
        self.b._healthy()
        c.ensure(self.publication=='direct' and self.pending==self.target and self.flushed_ok,
                 'generation direct output lacks verified writer')
        row=self.b._open(self.target,sha=self.sha)
        c.ensure(row.identity==self.identity and row.size==self.size,
                 'generation direct output physical identity differs')
        self.b._refresh(self.target.parent,{self.target.name:self.identity})
        self.b._cap()
        self.finished=True
    @_guarded_hook
    def before_move(self):
        self.b._healthy()
        c.ensure(self.publication=='move' and self.held is not None,'generation move lacks pending custody')
        self.b._namespace(self.target.parent) if self.target.parent in self.b.namespaces else None
        self.close()
        if self.target in self.b.records:
            self.old=self.b._drop(self.target)
    @_guarded_hook
    def moved(self):
        self.b._healthy()
        self._final(removed=(self.pending.name,))
    @_guarded_hook
    def linked(self):
        self.b._healthy()
        c.ensure(self.publication=='link' and self.held is not None,'generation link lacks pending custody')
        row=self.b.native.inspect(self.pending,self.held.handle,False,sha=self.sha,links=2)
        target_id=self.b.native.ident(self.held.handle)
        c.ensure(row.identity==self.identity and target_id==self.identity,'generation linked physical identity differs')
        self.b._refresh(self.target.parent,{self.pending.name:self.identity,self.target.name:self.identity})
    @_guarded_hook
    def retire_link_temporary(self):
        self.b._healthy()
        c.ensure(self.publication=='link' and self.held is not None,'generation link temporary lacks custody')
        row=self.held
        self.close()  # No final no-DELETE hold is opened before retirement.
        self.b._delete_owned(self.pending,row,links=2)
        self._final(removed=(self.pending.name,))
    @_guarded_hook
    def _final(self,removed):
        self.b._healthy()
        row=self.b._open(self.target,sha=self.sha)
        c.ensure(row.identity==self.identity and row.size==self.size,'generation published physical identity differs')
        self.b._refresh(self.target.parent,{self.target.name:self.identity},removed=removed)
        self.b._cap()
        self.finished=True
    def close(self):
        if self.held is not None:
            c.ensure(self.b.native.ident(self.held.handle)==self.held.identity,"generation closing pending identity changed")
            self.b.native.close(self.held.handle)
            self.b.closed_count+=1
            self.held=None

class DirectoryTransaction:
    def __init__(self,b,target):
        self.b=b
        self.target=target
        self.pending=None
        self.identity=None
        self.handle=None
        self.finished=False
    @_guarded_hook
    def create_direct(self):
        c.ensure(self.b.policy_version>=6 and self.pending is None,'invalid direct directory creation')
        parent=self.b.records[self.target.parent].handle
        handle=self.b.native.create_directory(parent,self.target.name)
        self.created(self.target,handle)
        self.directed()
    @_guarded_hook
    def created(self,pending,handle=None):
        self.b._healthy()
        c.ensure(self.pending is None,'generation directory temporary already registered')
        pending=Path(pending)
        c.ensure(pending.parent==self.target.parent and pending not in self.b.records,'generation pending directory path differs')
        self.pending=pending
        self.handle=self.b.native.opened(pending,True) if handle is None else handle
        self.b.opened_count+=1
        row=self.b.native.inspect(pending,self.handle,True)
        if handle is not None:
            c.ensure(os.path.normcase(str(self.b.native.held_path(handle)))==os.path.normcase(str(pending)),
                     'generation direct directory handle path differs')
        c.ensure(not self.b.native.namespace(self.handle),'generation pending directory is not empty')
        self.identity=row.identity
        self.b._refresh(pending.parent,{pending.name:self.identity})
    @_guarded_hook
    def before_move(self):
        self.b._healthy()
        c.ensure(self.handle is not None,'generation directory original custody absent')
        c.ensure(self.b.native.ident(self.handle)==self.identity and not self.b.native.namespace(self.handle),'generation pending directory identity changed')
        self.b._namespace(self.target.parent)
        self.close()
    @_guarded_hook
    def moved(self):
        self.b._healthy()
        row=self.b._open(self.target,True)
        c.ensure(row.identity==self.identity and not self.b.namespaces[self.target],'generation moved directory physical identity differs')
        self.b._refresh(self.target.parent,{self.target.name:self.identity},removed=(self.pending.name,))
        self.finished=True

    @_guarded_hook
    def directed(self):
        self.b._healthy()
        c.ensure(self.b.policy_version>=6 and self.pending==self.target and self.handle is not None
                 and self.b.native.ident(self.handle)==self.identity and not self.b.native.namespace(self.handle),
                 'generation direct directory identity changed')
        row=self.b._open(self.target,True)
        c.ensure(row.identity==self.identity and not self.b.namespaces[self.target],
                 'generation direct directory physical identity differs')
        self.close()
        self.b._refresh(self.target.parent,{self.target.name:self.identity})
        self.finished=True
    def close(self):
        if self.handle is not None:
            c.ensure(self.b.native.ident(self.handle)==self.identity,"generation closing directory identity changed")
            self.b.native.close(self.handle)
            self.b.closed_count+=1
            self.handle=None
