#define WIN32_LEAN_AND_MEAN
#define _WIN32_WINNT 0x0602
#include <windows.h>
#include <string.h>
#include "scan.h"

#define BUFFER_BYTES (256U * 1024U)
#define BAD_INDEX UINT64_MAX
static int32_t fail(SqResultV2 *r, uint32_t status, DWORD error, uint64_t index) {
    r->status = status; r->winerror = error; r->failed_index = index;
    return (int32_t)status;
}
static int equal_id(const uint8_t *a, const uint8_t *b) {
    unsigned i; for (i = 0; i < 16; ++i) if (a[i] != b[i]) return 0;
    return 1;
}
static int unnamed_data(const WCHAR *p, DWORD bytes) {
    static const WCHAR expected[] = L"::$DATA";
    unsigned i;
    if (bytes != 14) return 0;
    for (i = 0; i < 7; ++i) if (p[i] != expected[i]) return 0;
    return 1;
}
static int dot_name(const WCHAR *p, DWORD bytes) {
    return (bytes == 2 && p[0] == L'.') || (bytes == 4 && p[0] == L'.' && p[1] == L'.');
}
static int query(HANDLE h, FILE_INFO_BY_HANDLE_CLASS kind, void *buffer, DWORD bytes, SqResultV2 *r) {
    ++r->queries;
    return GetFileInformationByHandleEx(h, kind, buffer, bytes) != 0;
}

__declspec(dllexport) int32_t __cdecl softqp_metadata_census_v2(const SqRequestV2 *q, SqResultV2 *r) {
    uint64_t i;
    unsigned char *buffer;
    SqObjectV2 *objects;
    SqDirectoryV2 *directories;
    SqNameV2 *entries;
    unsigned char *names;
    if (!r) return 1;
    r->magic = SQ_MAGIC; r->version = SQ_VERSION; r->header_bytes = sizeof(*r);
    r->entry_bytes = sizeof(SqObjectV2); r->pointer_bits = 64; r->flags = 0;
    r->status = r->winerror = 0; r->visited_objects = r->visited_directories = 0;
    r->namespace_entries = r->name_bytes = r->queries = 0; r->failed_index = BAD_INDEX;
    if (!q || q->magic != SQ_MAGIC || q->version != SQ_VERSION || q->header_bytes != sizeof(*q)
        || q->entry_bytes != sizeof(SqObjectV2) || q->pointer_bits != 64 || q->flags
        || q->reserved0 || q->reserved1) return fail(r, 1, 0, BAD_INDEX);
    if (q->object_count > SQ_MAX_OBJECTS || q->directory_capacity > SQ_MAX_OBJECTS
        || q->entry_capacity > SQ_MAX_OBJECTS || q->name_capacity > SQ_MAX_NAME_BYTES
        || (q->object_count && !q->objects) || (q->directory_capacity && !q->directories)
        || (q->entry_capacity && !q->entries) || (q->name_capacity && !q->names)
        || q->object_count > SIZE_MAX / sizeof(SqObjectV2)
        || q->directory_capacity > SIZE_MAX / sizeof(SqDirectoryV2)
        || q->entry_capacity > SIZE_MAX / sizeof(SqNameV2)) return fail(r, 2, 0, BAD_INDEX);
    objects = (SqObjectV2 *)(uintptr_t)q->objects;
    directories = (SqDirectoryV2 *)(uintptr_t)q->directories;
    entries = (SqNameV2 *)(uintptr_t)q->entries;
    names = (unsigned char *)(uintptr_t)q->names;
    buffer = (unsigned char *)HeapAlloc(GetProcessHeap(), 0, BUFFER_BYTES);
    if (!buffer) return fail(r, 3, ERROR_NOT_ENOUGH_MEMORY, BAD_INDEX);
    for (i = 0; i < q->object_count; ++i) {
        const SqObjectV2 *e = &objects[i];
        HANDLE h = (HANDLE)(uintptr_t)e->handle;
        FILE_ID_INFO id;
        FILE_STANDARD_INFO standard;
        FILE_BASIC_INFO basic;
        BOOL directory = (e->kind_flags & 1U) != 0;
        DWORD error = 0;
        uint32_t status = 0;
        if ((e->kind_flags & ~1U) || e->reserved || e->eof < 0 || (uint64_t)e->eof > SQ_LIMIT) {
            status = 2; goto object_failed;
        }
        if (!query(h, FileIdInfo, &id, sizeof(id), r)) { error = GetLastError(); status = 3; goto object_failed; }
        if (id.VolumeSerialNumber != e->volume || !equal_id(id.FileId.Identifier, e->file_id)) {
            status = 4; goto object_failed;
        }
        if (!query(h, FileStandardInfo, &standard, sizeof(standard), r)) {
            error = GetLastError(); status = 3; goto object_failed;
        }
        /* Directory EOF/link counts are not compared with Held.size=0/link1:
           preserve the reference's range/type/deletion checks for directories. */
        if (standard.DeletePending || !!standard.Directory != !!directory || standard.EndOfFile.QuadPart < 0
            || (uint64_t)standard.EndOfFile.QuadPart > SQ_LIMIT
            || (!directory && (standard.NumberOfLinks != e->links || standard.EndOfFile.QuadPart != e->eof))) {
            status = 5; goto object_failed;
        }
        if (!query(h, FileBasicInfo, &basic, sizeof(basic), r)) {
            error = GetLastError(); status = 3; goto object_failed;
        }
        if (basic.CreationTime.QuadPart != e->creation || basic.LastWriteTime.QuadPart != e->write
            || basic.ChangeTime.QuadPart != e->change || basic.FileAttributes != e->attributes
            || basic.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) { status = 6; goto object_failed; }
        if (!query(h, FileStreamInfo, buffer, BUFFER_BYTES, r)) {
            error = GetLastError();
            if (!(directory && error == ERROR_HANDLE_EOF)) { status = 7; goto object_failed; }
        } else {
            FILE_STREAM_INFO *s = (FILE_STREAM_INFO *)buffer;
            if (directory || s->NextEntryOffset || s->StreamSize.QuadPart != standard.EndOfFile.QuadPart
                || s->StreamAllocationSize.QuadPart < 0 || !unnamed_data(s->StreamName, s->StreamNameLength)) {
                error = 0; status = 7; goto object_failed;
            }
        }
        ++r->visited_objects;
        if (directory) {
            FILE_INFO_BY_HANDLE_CLASS kind = FileIdBothDirectoryRestartInfo;
            SqDirectoryV2 *d;
            if (r->visited_directories >= q->directory_capacity) { status = 9; goto object_failed; }
            d = &directories[r->visited_directories];
            d->parent_index = i; d->first_entry = r->namespace_entries; d->entry_count = d->name_bytes = 0;
            for (;;) {
                size_t offset = 0;
                if (!query(h, kind, buffer, BUFFER_BYTES, r)) {
                    error = GetLastError();
                    if (error == ERROR_NO_MORE_FILES) { error = 0; break; }
                    status = 8; goto object_failed;
                }
                kind = FileIdBothDirectoryInfo;
                for (;;) {
                    FILE_ID_BOTH_DIR_INFO *n;
                    size_t minimum;
                    if (offset > BUFFER_BYTES - offsetof(FILE_ID_BOTH_DIR_INFO, FileName)) {
                        status = 8; goto object_failed;
                    }
                    n = (FILE_ID_BOTH_DIR_INFO *)(buffer + offset);
                    minimum = offsetof(FILE_ID_BOTH_DIR_INFO, FileName) + (size_t)n->FileNameLength;
                    if ((n->FileNameLength & 1U) || minimum > BUFFER_BYTES - offset) { status = 8; goto object_failed; }
                    if (!dot_name(n->FileName, n->FileNameLength)) {
                        SqNameV2 *destination;
                        uint32_t byte;
                        if (n->FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) { status = 8; goto object_failed; }
                        if (r->namespace_entries >= q->entry_capacity
                            || n->FileNameLength > q->name_capacity - r->name_bytes) { status = 9; goto object_failed; }
                        destination = &entries[r->namespace_entries];
                        destination->parent_index = i; destination->name_offset = r->name_bytes;
                        destination->file_id = (uint64_t)n->FileId.QuadPart; destination->eof = n->EndOfFile.QuadPart;
                        destination->attributes = n->FileAttributes; destination->name_bytes = n->FileNameLength;
                        for (byte = 0; byte < n->FileNameLength; ++byte)
                            names[r->name_bytes + byte] = ((const unsigned char *)n->FileName)[byte];
                        r->name_bytes += n->FileNameLength; ++r->namespace_entries;
                        d->name_bytes += n->FileNameLength; ++d->entry_count;
                    }
                    if (!n->NextEntryOffset) break;
                    if ((n->NextEntryOffset & 7U) || n->NextEntryOffset < minimum
                        || n->NextEntryOffset > BUFFER_BYTES - offset - offsetof(FILE_ID_BOTH_DIR_INFO, FileName)) {
                        status = 8; goto object_failed;
                    }
                    offset += n->NextEntryOffset;
                }
            }
            ++r->visited_directories;
        }
        continue;
object_failed:
        HeapFree(GetProcessHeap(), 0, buffer);
        return fail(r, status, error, i);
    }
    HeapFree(GetProcessHeap(), 0, buffer);
    return 0;
}


/* Each worker owns disjoint object handles and output buffers. The public
   wire format and the serial validator remain unchanged. */
#define WORKERS 8U
#define PARALLEL_MIN 1024U
typedef struct {
    SqRequestV2 q;
    SqResultV2 r;
    int32_t status;
    HANDLE thread;
    uint64_t offset;
    SqDirectoryV2 *directories;
    SqNameV2 *entries;
    unsigned char *names;
} SqWorker;

static DWORD WINAPI census_worker(void *arg) {
    SqWorker *w = (SqWorker *)arg;
    w->status = softqp_metadata_census_v2(&w->q, &w->r);
    return 0;
}

__declspec(dllexport) int32_t __cdecl softqp_metadata_parallel_census_v2(
    const SqRequestV2 *q, SqResultV2 *r) {
    SqWorker workers[WORKERS] = {0};
    uint32_t count = 0, k;
    uint64_t i, dpos = 0, epos = 0, npos = 0, offset = 0;
    DWORD error = 0;
    int32_t status = 0;
    HANDLE heap = GetProcessHeap();
    if (!r || !q || q->magic != SQ_MAGIC || q->version != SQ_VERSION
        || q->header_bytes != sizeof(*q) || q->entry_bytes != sizeof(SqObjectV2)
        || q->pointer_bits != 64 || q->flags || q->reserved0 || q->reserved1
        || q->object_count < PARALLEL_MIN || q->object_count > SQ_MAX_OBJECTS
        || q->directory_capacity > SQ_MAX_OBJECTS || q->entry_capacity > SQ_MAX_OBJECTS
        || q->name_capacity > SQ_MAX_NAME_BYTES || !q->objects
        || (q->directory_capacity && !q->directories)
        || (q->entry_capacity && !q->entries) || (q->name_capacity && !q->names))
        return softqp_metadata_census_v2(q, r);
    /* Initialize the result ABI using the same serial empty request. */
    {
        SqRequestV2 empty = {0};
        empty.magic = SQ_MAGIC; empty.version = SQ_VERSION; empty.header_bytes = sizeof(empty);
        empty.entry_bytes = sizeof(SqObjectV2); empty.pointer_bits = 64;
        (void)softqp_metadata_census_v2(&empty, r);
    }
    for (k = 0; k < WORKERS; ++k) {
        SqWorker *w = &workers[k];
        uint64_t remaining = q->object_count - offset;
        uint64_t n = remaining / (WORKERS - k);
        w->offset = offset;
        w->directories = (SqDirectoryV2 *)HeapAlloc(heap, 0,
            (SIZE_T)(q->directory_capacity ? q->directory_capacity : 1) * sizeof(SqDirectoryV2));
        w->entries = (SqNameV2 *)HeapAlloc(heap, 0,
            (SIZE_T)(q->entry_capacity ? q->entry_capacity : 1) * sizeof(SqNameV2));
        w->names = (unsigned char *)HeapAlloc(heap, 0, (SIZE_T)(q->name_capacity ? q->name_capacity : 1));
        if (!w->directories || !w->entries || !w->names) {
            status = 3; error = ERROR_NOT_ENOUGH_MEMORY; goto cleanup;
        }
        w->q = *q;
        w->q.object_count = n;
        w->q.objects = q->objects + offset * sizeof(SqObjectV2);
        w->q.directories = (uint64_t)(uintptr_t)w->directories;
        w->q.entries = (uint64_t)(uintptr_t)w->entries;
        w->q.names = (uint64_t)(uintptr_t)w->names;
        offset += n;
    }
    for (k = 0; k < WORKERS; ++k) {
        workers[k].thread = CreateThread(NULL, 0, census_worker, &workers[k], 0, NULL);
        if (!workers[k].thread) { status = 3; error = GetLastError(); break; }
        ++count;
    }
    /* All started workers must finish before their buffers can be released. */
    for (k = 0; k < count; ++k) {
        if (WaitForSingleObject(workers[k].thread, INFINITE) != WAIT_OBJECT_0) {
            /* An unconfirmed worker may still access its stack and buffers.
               End the owned process before either can be released. */
            TerminateProcess(GetCurrentProcess(), ERROR_INVALID_HANDLE);
            Sleep(INFINITE);
        }
        CloseHandle(workers[k].thread);
        workers[k].thread = NULL;
    }
    if (status) goto cleanup;
    for (k = 0; k < WORKERS; ++k) {
        SqWorker *w = &workers[k];
        SqDirectoryV2 *out_d = (SqDirectoryV2 *)(uintptr_t)q->directories;
        SqNameV2 *out_e = (SqNameV2 *)(uintptr_t)q->entries;
        unsigned char *out_n = (unsigned char *)(uintptr_t)q->names;
        if (w->status || w->r.status) {
            *r = w->r;
            if (r->failed_index != BAD_INDEX) r->failed_index += w->offset;
            status = (int32_t)r->status;
            goto cleanup_result;
        }
        if (w->r.visited_directories > q->directory_capacity - dpos
            || w->r.namespace_entries > q->entry_capacity - epos
            || w->r.name_bytes > q->name_capacity - npos) {
            status = 9; error = ERROR_INSUFFICIENT_BUFFER; goto cleanup;
        }
        for (i = 0; i < w->r.visited_directories; ++i) {
            SqDirectoryV2 d = w->directories[i];
            d.parent_index += w->offset; d.first_entry += epos;
            out_d[dpos++] = d;
        }
        for (i = 0; i < w->r.namespace_entries; ++i) {
            SqNameV2 n = w->entries[i];
            n.parent_index += w->offset; n.name_offset += npos;
            out_e[epos++] = n;
        }
        if (w->r.name_bytes) CopyMemory(out_n + npos, w->names, (SIZE_T)w->r.name_bytes);
        npos += w->r.name_bytes;
        r->visited_objects += w->r.visited_objects;
        r->queries += w->r.queries;
    }
    r->visited_directories = dpos; r->namespace_entries = epos; r->name_bytes = npos;
    goto cleanup_result;
cleanup:
    if (status) (void)fail(r, (uint32_t)status, error, BAD_INDEX);
cleanup_result:
    for (k = 0; k < WORKERS; ++k) {
        if (workers[k].directories) HeapFree(heap, 0, workers[k].directories);
        if (workers[k].entries) HeapFree(heap, 0, workers[k].entries);
        if (workers[k].names) HeapFree(heap, 0, workers[k].names);
    }
    return status;
}


/* Compare exact UTF-16 names against the independently admitted namespace.
   The wire records are little-endian: parent:u64, id:u64, eof:i64,
   attributes:u32, name_bytes:u32, followed by the name. */
typedef struct {
    uint64_t parent, id;
    int64_t eof;
    uint32_t attributes, length;
} ExpectedName;
typedef struct {
    ExpectedName value;
    const uint8_t *name;
    int used;
} ExpectedSlot;
_Static_assert(sizeof(ExpectedName) == 32, "expected namespace header");
static uint64_t name_hash(uint64_t parent, const uint8_t *name, uint32_t length) {
    uint64_t h = UINT64_C(14695981039346656037) ^ parent;
    uint32_t i;
    for (i = 0; i < length; ++i) { h ^= name[i]; h *= UINT64_C(1099511628211); }
    return h;
}
static int same_name(const ExpectedSlot *s, uint64_t parent, const uint8_t *name, uint32_t length) {
    return s->name && s->value.parent == parent && s->value.length == length
        && memcmp(s->name, name, length) == 0;
}
static int valid_utf16(const uint8_t *p, uint32_t length) {
    uint32_t i;
    if (!length || length > 510U || (length & 1U)) return 0;
    for (i = 0; i < length; i += 2) {
        uint16_t c;
        CopyMemory(&c, p + i, sizeof(c));
        if (c >= 0xdc00U && c <= 0xdfffU) return 0;
        if (c >= 0xd800U && c <= 0xdbffU) {
            if (i + 2 >= length) return 0;
            CopyMemory(&c, p + i + 2, sizeof(c));
            if (c < 0xdc00U || c > 0xdfffU) return 0;
            i += 2;
        }
    }
    return 1;
}
__declspec(dllexport) int32_t __cdecl softqp_metadata_compare_v2(
    const SqRequestV2 *q, const uint8_t *expected, uint64_t bytes, SqResultV2 *r) {
    ExpectedSlot *table = NULL;
    SqNameV2 *entries;
    const uint8_t *names;
    uint64_t cap = 1, pos = 0, count = 0, i;
    int32_t status = softqp_metadata_parallel_census_v2(q, r);
    if (status || !r || !q) return status;
    if ((bytes && !expected) || bytes > SQ_MAX_NAME_BYTES + SQ_MAX_OBJECTS * sizeof(ExpectedName))
        return fail(r, 8, 0, BAD_INDEX);
    while (cap < 2 * (r->namespace_entries + 1)) cap *= 2;
    table = (ExpectedSlot *)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, (SIZE_T)cap * sizeof(*table));
    if (!table) return fail(r, 3, ERROR_NOT_ENOUGH_MEMORY, BAD_INDEX);
    while (pos < bytes) {
        ExpectedName n;
        uint64_t slot;
        if (bytes - pos < sizeof(n)) goto invalid;
        CopyMemory(&n, expected + pos, sizeof(n)); pos += sizeof(n);
        if (n.parent >= q->object_count || n.eof < 0 || (uint64_t)n.eof > SQ_LIMIT
            || (n.attributes & FILE_ATTRIBUTE_REPARSE_POINT) || n.length > bytes - pos
            || !valid_utf16(expected + pos, n.length) || count >= r->namespace_entries) goto invalid;
        slot = name_hash(n.parent, expected + pos, n.length) & (cap - 1);
        while (table[slot].name) {
            if (same_name(&table[slot], n.parent, expected + pos, n.length)) goto invalid;
            slot = (slot + 1) & (cap - 1);
        }
        table[slot].value = n; table[slot].name = expected + pos;
        pos += n.length; ++count;
    }
    if (count != r->namespace_entries) goto invalid;
    entries = (SqNameV2 *)(uintptr_t)q->entries;
    names = (const uint8_t *)(uintptr_t)q->names;
    for (i = 0; i < r->namespace_entries; ++i) {
        SqNameV2 *n = &entries[i];
        uint64_t slot;
        if (n->name_offset > r->name_bytes || n->name_bytes > r->name_bytes - n->name_offset)
            goto invalid;
        slot = name_hash(n->parent_index, names + n->name_offset, n->name_bytes) & (cap - 1);
        while (table[slot].name && !same_name(&table[slot], n->parent_index,
                                             names + n->name_offset, n->name_bytes))
            slot = (slot + 1) & (cap - 1);
        if (!table[slot].name || table[slot].used || table[slot].value.id != n->file_id
            || table[slot].value.eof != n->eof || table[slot].value.attributes != n->attributes)
            goto invalid;
        table[slot].used = 1;
    }
    HeapFree(GetProcessHeap(), 0, table);
    return 0;
invalid:
    HeapFree(GetProcessHeap(), 0, table);
    return fail(r, 8, 0, BAD_INDEX);
}
