#define WIN32_LEAN_AND_MEAN
#define _WIN32_WINNT 0x0602
#include <windows.h>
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
