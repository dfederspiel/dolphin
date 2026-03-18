#!/usr/bin/env python3
"""
FAT16/FAT32 filesystem tool for SD2SP2 raw images.

Reads and writes files directly to/from a FAT image without mounting.
No external dependencies required. Auto-detects FAT16 vs FAT32.

Usage:
    python sd2sp2_fs.py <image> ls [/path]
    python sd2sp2_fs.py <image> put <local_file> [/dest_path]
    python sd2sp2_fs.py <image> get <image_path> [local_dest]
    python sd2sp2_fs.py <image> mkdir /path
    python sd2sp2_fs.py <image> rm /path
    python sd2sp2_fs.py <image> info

Examples:
    python sd2sp2_fs.py sd2sp2.raw ls
    python sd2sp2_fs.py sd2sp2.raw mkdir /SWISS
    python sd2sp2_fs.py sd2sp2.raw put boot.dol /SWISS/BOOT.DOL
    python sd2sp2_fs.py sd2sp2.raw get /SWISS/BOOT.DOL ./backup.dol
    python sd2sp2_fs.py sd2sp2.raw rm /AUTOEXEC.DOL
    python sd2sp2_fs.py sd2sp2.raw info
"""

import struct
import sys
import os
import time


class FATImage:
    """Read/write access to a FAT16 or FAT32 formatted raw image file."""

    def __init__(self, path: str):
        self.path = path
        self.f = open(path, 'r+b')
        self._read_bpb()

    def _read_bpb(self):
        self.f.seek(0)
        boot = self.f.read(512)

        if boot[510] != 0x55 or boot[511] != 0xAA:
            raise ValueError("Invalid boot signature")

        self.bytes_per_sector = struct.unpack_from('<H', boot, 11)[0]
        self.sectors_per_cluster = boot[13]
        self.reserved_sectors = struct.unpack_from('<H', boot, 14)[0]
        self.num_fats = boot[16]
        self.root_entry_count = struct.unpack_from('<H', boot, 17)[0]
        total_sectors_16 = struct.unpack_from('<H', boot, 19)[0]
        fat_sectors_16 = struct.unpack_from('<H', boot, 22)[0]
        total_sectors_32 = struct.unpack_from('<I', boot, 32)[0]
        fat_sectors_32 = struct.unpack_from('<I', boot, 36)[0]

        self.total_sectors = total_sectors_16 if total_sectors_16 != 0 else total_sectors_32
        self.fat_sectors = fat_sectors_16 if fat_sectors_16 != 0 else fat_sectors_32
        self.cluster_size = self.bytes_per_sector * self.sectors_per_cluster

        self.fat_start = self.reserved_sectors
        self.root_dir_sectors = (self.root_entry_count * 32 + self.bytes_per_sector - 1) // self.bytes_per_sector
        self.data_start = self.fat_start + self.num_fats * self.fat_sectors + self.root_dir_sectors

        data_sectors = self.total_sectors - self.data_start
        self.total_clusters = data_sectors // self.sectors_per_cluster

        # Detect FAT type by cluster count (Microsoft spec)
        if self.total_clusters < 4085:
            raise ValueError("FAT12 not supported")
        elif self.total_clusters < 65525:
            self.fat_type = 16
            self.root_cluster = None  # FAT16 root dir is in fixed area
        else:
            self.fat_type = 32
            self.root_cluster = struct.unpack_from('<I', boot, 44)[0]

    def close(self):
        self.f.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    # --- FAT access ---

    def _read_fat_entry(self, cluster: int) -> int:
        offset = self.fat_start * self.bytes_per_sector + cluster * (4 if self.fat_type == 32 else 2)
        self.f.seek(offset)
        if self.fat_type == 32:
            return struct.unpack('<I', self.f.read(4))[0] & 0x0FFFFFFF
        else:
            return struct.unpack('<H', self.f.read(2))[0]

    def _write_fat_entry(self, cluster: int, value: int):
        entry_size = 4 if self.fat_type == 32 else 2
        for i in range(self.num_fats):
            offset = (self.fat_start + i * self.fat_sectors) * self.bytes_per_sector + cluster * entry_size
            self.f.seek(offset)
            if self.fat_type == 32:
                # Preserve top 4 bits
                self.f.seek(offset)
                old = struct.unpack('<I', self.f.read(4))[0]
                value_masked = (old & 0xF0000000) | (value & 0x0FFFFFFF)
                self.f.seek(offset)
                self.f.write(struct.pack('<I', value_masked))
            else:
                self.f.write(struct.pack('<H', value))

    def _is_end_of_chain(self, value: int) -> bool:
        if self.fat_type == 32:
            return value >= 0x0FFFFFF8
        else:
            return value >= 0xFFF8

    def _end_of_chain_marker(self) -> int:
        return 0x0FFFFFFF if self.fat_type == 32 else 0xFFFF

    def _cluster_to_offset(self, cluster: int) -> int:
        return (self.data_start + (cluster - 2) * self.sectors_per_cluster) * self.bytes_per_sector

    def _read_cluster(self, cluster: int) -> bytes:
        self.f.seek(self._cluster_to_offset(cluster))
        return self.f.read(self.cluster_size)

    def _write_cluster(self, cluster: int, data: bytes):
        self.f.seek(self._cluster_to_offset(cluster))
        self.f.write(data[:self.cluster_size])

    def _get_cluster_chain(self, start_cluster: int) -> list:
        chain = []
        c = start_cluster
        while c >= 2 and not self._is_end_of_chain(c) and c < self.total_clusters + 2:
            chain.append(c)
            c = self._read_fat_entry(c)
        return chain

    def _alloc_clusters(self, count: int) -> list:
        allocated = []
        c = getattr(self, '_next_free_hint', 2)
        max_c = self.total_clusters + 2
        # Search from hint, then wrap around if needed
        start = c
        wrapped = False
        while len(allocated) < count:
            if c >= max_c:
                if wrapped:
                    break
                wrapped = True
                c = 2
            if c == start and wrapped:
                break
            if self._read_fat_entry(c) == 0x0000:
                allocated.append(c)
            c += 1
        if len(allocated) < count:
            raise OSError(f"Not enough free space (need {count} clusters, found {len(allocated)})")
        self._next_free_hint = c
        for i in range(len(allocated) - 1):
            self._write_fat_entry(allocated[i], allocated[i + 1])
        self._write_fat_entry(allocated[-1], self._end_of_chain_marker())
        return allocated

    def _free_chain(self, start_cluster: int):
        chain = self._get_cluster_chain(start_cluster)
        for c in chain:
            self._write_fat_entry(c, 0x0000)

    # --- Directory entries ---

    @staticmethod
    def _parse_entry(raw: bytes) -> dict | None:
        if raw[0] == 0x00:
            return None
        if raw[0] == 0xE5:
            return {'deleted': True}
        attr = raw[11]
        if attr == 0x0F:
            return {'lfn': True}

        name = raw[0:8].decode('ascii', errors='replace').rstrip()
        ext = raw[8:11].decode('ascii', errors='replace').rstrip()
        filename = f"{name}.{ext}" if ext else name

        cluster_hi = struct.unpack_from('<H', raw, 20)[0]
        cluster_lo = struct.unpack_from('<H', raw, 26)[0]
        cluster = (cluster_hi << 16) | cluster_lo
        size = struct.unpack_from('<I', raw, 28)[0]

        return {
            'filename': filename,
            'attr': attr,
            'is_dir': bool(attr & 0x10),
            'is_volume': bool(attr & 0x08),
            'cluster': cluster,
            'size': size,
            'raw': bytearray(raw),
        }

    @staticmethod
    def _make_83_name(filename: str) -> bytes:
        filename = filename.upper().strip()
        if '.' in filename:
            name, ext = filename.rsplit('.', 1)
        else:
            name, ext = filename, ''
        name = name[:8].ljust(8)
        ext = ext[:3].ljust(3)
        return (name + ext).encode('ascii')

    @staticmethod
    def _make_dir_entry(name_83: bytes, attr: int, cluster: int, size: int) -> bytes:
        entry = bytearray(32)
        entry[0:11] = name_83
        entry[11] = attr
        now = time.localtime()
        fat_time = (now.tm_hour << 11) | (now.tm_min << 5) | (now.tm_sec // 2)
        fat_date = ((now.tm_year - 1980) << 9) | (now.tm_mon << 5) | now.tm_mday
        struct.pack_into('<H', entry, 14, fat_time)
        struct.pack_into('<H', entry, 16, fat_date)
        struct.pack_into('<H', entry, 22, fat_time)
        struct.pack_into('<H', entry, 24, fat_date)
        struct.pack_into('<H', entry, 20, (cluster >> 16) & 0xFFFF)  # cluster high
        struct.pack_into('<H', entry, 26, cluster & 0xFFFF)          # cluster low
        struct.pack_into('<I', entry, 28, size)
        return bytes(entry)

    # --- Directory I/O ---

    def _read_root_dir_fat16(self) -> list[tuple[int, bytes]]:
        entries = []
        base = (self.fat_start + self.num_fats * self.fat_sectors) * self.bytes_per_sector
        for i in range(self.root_entry_count):
            offset = base + i * 32
            self.f.seek(offset)
            raw = self.f.read(32)
            entries.append((offset, raw))
        return entries

    def _read_subdir(self, start_cluster: int) -> list[tuple[int, bytes]]:
        entries = []
        for cluster in self._get_cluster_chain(start_cluster):
            base = self._cluster_to_offset(cluster)
            for i in range(self.cluster_size // 32):
                offset = base + i * 32
                self.f.seek(offset)
                raw = self.f.read(32)
                entries.append((offset, raw))
        return entries

    def _read_dir_entries(self, cluster) -> list[tuple[int, bytes]]:
        if cluster is None and self.fat_type == 16:
            return self._read_root_dir_fat16()
        if cluster is None:
            cluster = self.root_cluster
        return self._read_subdir(cluster)

    def _list_dir(self, cluster) -> list[dict]:
        results = []
        for offset, raw in self._read_dir_entries(cluster):
            entry = self._parse_entry(raw)
            if entry is None:
                break
            if 'deleted' in entry or 'lfn' in entry:
                continue
            if entry['is_volume']:
                continue
            entry['offset'] = offset
            results.append(entry)
        return results

    def _find_in_dir(self, cluster, name: str) -> dict | None:
        target_83 = self._make_83_name(name)
        for entry in self._list_dir(cluster):
            entry_83 = self._make_83_name(entry['filename'])
            if entry_83 == target_83:
                return entry
        return None

    def _add_dir_entry(self, parent_cluster, entry_bytes: bytes) -> int:
        entries = self._read_dir_entries(parent_cluster)
        for offset, raw in entries:
            if raw[0] == 0x00 or raw[0] == 0xE5:
                self.f.seek(offset)
                self.f.write(entry_bytes)
                return offset

        if parent_cluster is None and self.fat_type == 16:
            raise OSError("Root directory is full")

        # Extend directory with another cluster
        actual_cluster = parent_cluster if parent_cluster is not None else self.root_cluster
        chain = self._get_cluster_chain(actual_cluster)
        new_clusters = self._alloc_clusters(1)
        self._write_fat_entry(chain[-1], new_clusters[0])
        self._write_cluster(new_clusters[0], bytes(self.cluster_size))
        offset = self._cluster_to_offset(new_clusters[0])
        self.f.seek(offset)
        self.f.write(entry_bytes)
        return offset

    # --- Path resolution ---

    def _resolve_path(self, path: str):
        path = path.replace('\\', '/').strip('/')
        if not path:
            return (None, None)

        parts = path.split('/')
        current_cluster = None

        for i, part in enumerate(parts):
            entry = self._find_in_dir(current_cluster, part)
            if entry is None:
                raise FileNotFoundError(f"'{part}' not found in '/{'/'.join(parts[:i+1])}'")
            if i < len(parts) - 1:
                if not entry['is_dir']:
                    raise NotADirectoryError(f"'{part}' is not a directory")
                current_cluster = entry['cluster']
            else:
                return (current_cluster, entry)

        return (current_cluster, None)

    def _resolve_parent(self, path: str):
        path = path.replace('\\', '/').strip('/')
        parts = path.split('/')
        basename = parts[-1]
        parent_path = '/'.join(parts[:-1])

        if not parent_path:
            return (None, basename)

        parent_cluster, entry = self._resolve_path(parent_path)
        if entry is None:
            raise FileNotFoundError(f"Parent '/{parent_path}' not found")
        if not entry['is_dir']:
            raise NotADirectoryError(f"'{parent_path}' is not a directory")
        return (entry['cluster'], basename)

    # --- Public API ---

    def ls(self, path: str = '/') -> list[dict]:
        path = path.strip('/')
        if not path:
            return self._list_dir(None)
        _, entry = self._resolve_path(path)
        if entry is None:
            return self._list_dir(None)
        if not entry['is_dir']:
            return [entry]
        return self._list_dir(entry['cluster'])

    def read_file(self, path: str) -> bytes:
        _, entry = self._resolve_path(path)
        if entry is None or entry['is_dir']:
            raise IsADirectoryError(f"'{path}' is a directory")
        if entry['size'] == 0:
            return b''
        data = bytearray()
        for cluster in self._get_cluster_chain(entry['cluster']):
            data.extend(self._read_cluster(cluster))
        return bytes(data[:entry['size']])

    def write_file(self, path: str, data: bytes):
        parent_cluster, basename = self._resolve_parent(path)
        existing = self._find_in_dir(parent_cluster, basename)

        if existing:
            if existing['is_dir']:
                raise IsADirectoryError(f"'{basename}' is a directory")
            if existing['cluster'] != 0:
                self._free_chain(existing['cluster'])
            if len(data) > 0:
                first_cluster = self._write_data_to_clusters(data)
            else:
                first_cluster = 0
            entry_bytes = self._make_dir_entry(
                self._make_83_name(basename), 0x20, first_cluster, len(data)
            )
            self.f.seek(existing['offset'])
            self.f.write(entry_bytes)
        else:
            if len(data) > 0:
                first_cluster = self._write_data_to_clusters(data)
            else:
                first_cluster = 0
            entry_bytes = self._make_dir_entry(
                self._make_83_name(basename), 0x20, first_cluster, len(data)
            )
            self._add_dir_entry(parent_cluster, entry_bytes)
        self.f.flush()

    def write_file_streaming(self, path: str, src_path: str):
        """Write a file from a local path, streaming in chunks to avoid loading into memory."""
        file_size = os.path.getsize(src_path)
        parent_cluster, basename = self._resolve_parent(path)
        existing = self._find_in_dir(parent_cluster, basename)

        if existing:
            if existing['is_dir']:
                raise IsADirectoryError(f"'{basename}' is a directory")
            if existing['cluster'] != 0:
                self._free_chain(existing['cluster'])

        if file_size == 0:
            first_cluster = 0
        else:
            clusters_needed = (file_size + self.cluster_size - 1) // self.cluster_size
            chain = self._alloc_clusters(clusters_needed)
            first_cluster = chain[0]

            with open(src_path, 'rb') as src:
                for cluster in chain:
                    chunk = src.read(self.cluster_size)
                    if len(chunk) < self.cluster_size:
                        chunk = chunk + bytes(self.cluster_size - len(chunk))
                    self._write_cluster(cluster, chunk)

        entry_bytes = self._make_dir_entry(
            self._make_83_name(basename), 0x20, first_cluster, file_size
        )
        if existing:
            self.f.seek(existing['offset'])
            self.f.write(entry_bytes)
        else:
            self._add_dir_entry(parent_cluster, entry_bytes)
        self.f.flush()

    def read_file_streaming(self, image_path: str, dest_path: str):
        """Read a file from the image to a local path, streaming."""
        _, entry = self._resolve_path(image_path)
        if entry is None or entry['is_dir']:
            raise IsADirectoryError(f"'{image_path}' is a directory")

        remaining = entry['size']
        with open(dest_path, 'wb') as out:
            if remaining == 0:
                return
            for cluster in self._get_cluster_chain(entry['cluster']):
                chunk_size = min(self.cluster_size, remaining)
                self.f.seek(self._cluster_to_offset(cluster))
                out.write(self.f.read(chunk_size))
                remaining -= chunk_size
                if remaining <= 0:
                    break

    def _write_data_to_clusters(self, data: bytes) -> int:
        clusters_needed = (len(data) + self.cluster_size - 1) // self.cluster_size
        chain = self._alloc_clusters(clusters_needed)
        for i, cluster in enumerate(chain):
            offset = i * self.cluster_size
            chunk = data[offset:offset + self.cluster_size]
            if len(chunk) < self.cluster_size:
                chunk = chunk + bytes(self.cluster_size - len(chunk))
            self._write_cluster(cluster, chunk)
        return chain[0]

    def mkdir(self, path: str):
        parent_cluster, basename = self._resolve_parent(path)
        existing = self._find_in_dir(parent_cluster, basename)
        if existing:
            if existing['is_dir']:
                return
            raise FileExistsError(f"'{basename}' exists as a file")

        chain = self._alloc_clusters(1)
        dir_cluster = chain[0]

        dir_data = bytearray(self.cluster_size)
        dot = self._make_dir_entry(b'.          ', 0x10, dir_cluster, 0)
        dir_data[0:32] = dot
        parent_c = parent_cluster if parent_cluster is not None else 0
        if self.fat_type == 32 and parent_cluster is None:
            parent_c = self.root_cluster
        dotdot = self._make_dir_entry(b'..         ', 0x10, parent_c, 0)
        dir_data[32:64] = dotdot
        self._write_cluster(dir_cluster, dir_data)

        entry_bytes = self._make_dir_entry(
            self._make_83_name(basename), 0x10, dir_cluster, 0
        )
        self._add_dir_entry(parent_cluster, entry_bytes)
        self.f.flush()

    def rm(self, path: str):
        parent_cluster, basename = self._resolve_parent(path)
        entry = self._find_in_dir(parent_cluster, basename)
        if entry is None:
            raise FileNotFoundError(f"'{path}' not found")

        if entry['is_dir']:
            contents = self._list_dir(entry['cluster'])
            real = [e for e in contents if e['filename'] not in ('.', '..')]
            if real:
                raise OSError(f"Directory '{path}' is not empty")

        self.f.seek(entry['offset'])
        self.f.write(b'\xE5')
        if entry['cluster'] != 0:
            self._free_chain(entry['cluster'])
        self.f.flush()

    def info(self) -> dict:
        free_clusters = 0
        for c in range(2, self.total_clusters + 2):
            if self._read_fat_entry(c) == 0x0000:
                free_clusters += 1
        return {
            'fat_type': self.fat_type,
            'total_size': self.total_sectors * self.bytes_per_sector,
            'cluster_size': self.cluster_size,
            'total_clusters': self.total_clusters,
            'free_clusters': free_clusters,
            'free_space': free_clusters * self.cluster_size,
            'used_space': (self.total_clusters - free_clusters) * self.cluster_size,
        }


def _format_size(n: int) -> str:
    if n >= 1024 * 1024 * 1024:
        return f"{n / (1024**3):.1f} GB"
    if n >= 1024 * 1024:
        return f"{n / (1024*1024):.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n} B"


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)

    image_path = sys.argv[1]
    command = sys.argv[2].lower()

    with FATImage(image_path) as img:
        if command == 'ls':
            path = sys.argv[3] if len(sys.argv) > 3 else '/'
            entries = img.ls(path)
            if not entries:
                print("(empty)")
                return
            for e in entries:
                kind = '<DIR>' if e['is_dir'] else f"{e['size']:>10,}"
                print(f"  {kind}  {e['filename']}")

        elif command == 'put':
            if len(sys.argv) < 4:
                print("Usage: sd2sp2_fs.py <image> put <local_file> [/dest_path]")
                sys.exit(1)
            local_file = sys.argv[3]
            if len(sys.argv) > 4:
                dest = sys.argv[4]
            else:
                dest = '/' + os.path.basename(local_file).upper()
            file_size = os.path.getsize(local_file)
            if file_size > 64 * 1024 * 1024:
                # Stream large files
                img.write_file_streaming(dest, local_file)
            else:
                with open(local_file, 'rb') as lf:
                    data = lf.read()
                img.write_file(dest, data)
            print(f"Wrote {_format_size(file_size)} -> {dest}")

        elif command == 'get':
            if len(sys.argv) < 4:
                print("Usage: sd2sp2_fs.py <image> get <image_path> [local_dest]")
                sys.exit(1)
            image_file = sys.argv[3]
            local_dest = sys.argv[4] if len(sys.argv) > 4 else os.path.basename(image_file)
            img.read_file_streaming(image_file, local_dest)
            size = os.path.getsize(local_dest)
            print(f"Read {_format_size(size)} <- {image_file} -> {local_dest}")

        elif command == 'mkdir':
            if len(sys.argv) < 4:
                print("Usage: sd2sp2_fs.py <image> mkdir /path")
                sys.exit(1)
            path = sys.argv[3].replace('\\', '/').strip('/')
            parts = path.split('/')
            for i in range(len(parts)):
                sub = '/'.join(parts[:i + 1])
                try:
                    img.mkdir(sub)
                except FileExistsError:
                    pass
            print(f"Created /{path}")

        elif command == 'rm':
            if len(sys.argv) < 4:
                print("Usage: sd2sp2_fs.py <image> rm /path")
                sys.exit(1)
            img.rm(sys.argv[3])
            print(f"Removed {sys.argv[3]}")

        elif command == 'info':
            info = img.info()
            print(f"Image: {image_path}")
            print(f"  Filesystem: FAT{info['fat_type']}")
            print(f"  Total size:  {_format_size(info['total_size'])}")
            print(f"  Cluster size: {_format_size(info['cluster_size'])}")
            print(f"  Used space:  {_format_size(info['used_space'])}")
            print(f"  Free space:  {_format_size(info['free_space'])}")
            print(f"  Clusters:    {info['total_clusters'] - info['free_clusters']} / {info['total_clusters']}")

        else:
            print(f"Unknown command: {command}")
            print("Commands: ls, put, get, mkdir, rm, info")
            sys.exit(1)


if __name__ == '__main__':
    main()
