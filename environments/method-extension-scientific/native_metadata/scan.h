#ifndef SOFTQP_METADATA_SCAN_H
#define SOFTQP_METADATA_SCAN_H
#include <stdint.h>
#include <stddef.h>
#define SQ_MAGIC UINT32_C(0x53515032)
#define SQ_VERSION 2U
#define SQ_MAX_OBJECTS UINT64_C(100000)
#define SQ_MAX_NAME_BYTES UINT64_C(67108864)
#define SQ_LIMIT (UINT64_C(8) << 30)
/* No packed structures: offsets are an explicitly checked Windows x64 ABI. */
typedef struct {
    uint64_t handle, volume;
    uint8_t file_id[16];
    int64_t eof, creation, write, change;
    uint32_t attributes, links, kind_flags, reserved;
} SqObjectV2;
typedef struct { uint64_t parent_index, first_entry, entry_count, name_bytes; } SqDirectoryV2;
typedef struct {
    uint64_t parent_index, name_offset, file_id;
    int64_t eof;
    uint32_t attributes, name_bytes;
} SqNameV2;
typedef struct {
    uint32_t magic, version, header_bytes, entry_bytes;
    uint32_t pointer_bits, flags, reserved0, reserved1;
    uint64_t object_count, objects;
    uint64_t directories, directory_capacity;
    uint64_t entries, entry_capacity;
    uint64_t names, name_capacity;
} SqRequestV2;
typedef struct {
    uint32_t magic, version, header_bytes, entry_bytes;
    uint32_t pointer_bits, flags, status, winerror;
    uint64_t visited_objects, visited_directories, namespace_entries, name_bytes;
    uint64_t queries, failed_index;
} SqResultV2;
_Static_assert(sizeof(void*) == 8, "Windows x64 required");
_Static_assert(sizeof(SqObjectV2) == 80, "object size");
_Static_assert(offsetof(SqObjectV2, file_id) == 16, "object id");
_Static_assert(offsetof(SqObjectV2, eof) == 32, "object eof");
_Static_assert(offsetof(SqObjectV2, creation) == 40, "object creation");
_Static_assert(offsetof(SqObjectV2, write) == 48, "object write");
_Static_assert(offsetof(SqObjectV2, change) == 56, "object change");
_Static_assert(offsetof(SqObjectV2, attributes) == 64, "object attrs");
_Static_assert(offsetof(SqObjectV2, links) == 68, "object links");
_Static_assert(offsetof(SqObjectV2, kind_flags) == 72, "object flags");
_Static_assert(offsetof(SqObjectV2, reserved) == 76, "object reserved");
_Static_assert(sizeof(SqDirectoryV2) == 32, "directory size");
_Static_assert(sizeof(SqNameV2) == 40, "name size");
_Static_assert(sizeof(SqRequestV2) == 96, "request size");
_Static_assert(sizeof(SqResultV2) == 80, "result size");
__declspec(dllexport) int32_t __cdecl softqp_metadata_census_v2(const SqRequestV2*, SqResultV2*);
__declspec(dllexport) int32_t __cdecl softqp_metadata_parallel_census_v2(const SqRequestV2*, SqResultV2*);
__declspec(dllexport) int32_t __cdecl softqp_metadata_compare_v2(const SqRequestV2*, const uint8_t*, uint64_t, SqResultV2*);
#endif
