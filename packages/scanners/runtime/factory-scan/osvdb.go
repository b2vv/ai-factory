package main

import (
	"archive/zip"
	"context"
	"crypto/md5"
	"crypto/sha256"
	"crypto/tls"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"hash/crc32"
	"io"
	"net/http"
	"os"
	"strings"
	"time"
)

const bucket = "https://osv-vulnerabilities.storage.googleapis.com/"

var sources = map[string]string{
	"npm":       bucket + "npm/all.zip",
	"Go":        bucket + "Go/all.zip",
	"crates.io": bucket + "crates.io/all.zip",
	"PyPI":      bucket + "PyPI/all.zip",
}
var osvTLS *tls.Config

func checkArchive(ctx context.Context, path string) {
	z, err := zip.OpenReader(path)
	need(err == nil, "invalid zip")
	defer z.Close()
	checkMembers(ctx, z.File, 8<<30)
}

func checkMembers(ctx context.Context, members []*zip.File, remaining int64) {
	found := false
	need(len(members) <= 1000000, "too many zip members")
	for _, member := range members {
		need(ctx.Err() == nil, "verification timed out")
		need(member.UncompressedSize64 <= uint64(min(remaining, 64<<20)), "zip expansion limit")
		f, err := member.Open()
		need(err == nil, "cannot open zip member")
		crc := crc32.NewIEEE()
		var advisory struct{ ID string }
		reader := io.TeeReader(f, crc)
		if !found && strings.HasSuffix(member.Name, ".json") {
			dec := json.NewDecoder(reader)
			found = dec.Decode(&advisory) == nil && advisory.ID != "" && dec.Decode(new(any)) == io.EOF
		}
		_, err = io.Copy(io.Discard, reader)
		closed := f.Close()
		need(err == nil && closed == nil && crc.Sum32() == member.CRC32, "bad zip member")
		remaining -= int64(member.UncompressedSize64)
	}
	need(found, "no advisory in zip")
}

func checkMD5(headers []string, digest []byte) {
	expected := "md5=" + base64.StdEncoding.EncodeToString(digest)
	found := false
	for _, header := range headers {
		for field := range strings.SplitSeq(header, ",") {
			if value := strings.TrimSpace(field); strings.HasPrefix(value, "md5=") {
				need(value == expected, "wrong MD5")
				found = true
			}
		}
	}
	need(found, "missing MD5")
}

func resetHint(path string) string {
	return "; deleting " + path + " accepts the next archive as the initial baseline"
}

// Keep the accepted baseline even when the check has expired or the zip is damaged.
func previous(path string) (p pointer) {
	st, err := os.Lstat(path)
	if os.IsNotExist(err) {
		return
	}
	need(err == nil && st.Mode().IsRegular() && st.Size() <= 4096, "unsafe pointer"+resetHint(path))
	b, err := os.ReadFile(path)
	need(err == nil && json.Unmarshal(b, &p) == nil && p.Size > 0 && p.Size <= 1e9 && !p.LastModified.IsZero() && !p.Checked.IsZero() && !p.LastModified.After(p.Checked), "invalid pointer"+resetHint(path))
	_, err = hex.DecodeString(p.SHA256)
	need(err == nil && len(p.SHA256) == 64, "invalid archive hash"+resetHint(path))
	return
}

func (r *run) refresh(e string, left int) pointer {
	base := r.home + "/osv"
	scannerDir(base)
	dir := base + "/" + e
	scannerDir(dir)
	path := dir + ".json"
	old := previous(path)
	if err := os.Remove(path + ".tmp"); !os.IsNotExist(err) {
		need(err == nil, "cannot clear temporary pointer")
	}
	files, err := os.ReadDir(dir)
	need(err == nil, "cannot list cache")
	for _, f := range files {
		name := f.Name()
		if name != old.SHA256+".zip" && (strings.HasPrefix(name, "download-") || len(name) == 68 && strings.HasSuffix(name, ".zip")) {
			need(os.Remove(dir+"/"+name) == nil, "cannot remove unused archive")
		}
	}
	need(freeSpace(dir) >= 1500000000, "need 1.5 GB free")
	end, ok := r.ctx.Deadline()
	if !ok {
		end = time.Now().Add(600 * time.Second)
	}
	// Reserve a share for each remaining store and time for cleanup.
	ctx, cancel := context.WithTimeout(r.ctx, time.Until(end)*3/(4*time.Duration(left)))
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, sources[e], nil)
	need(err == nil && req.URL.Scheme == "https", "invalid OSV address")
	transport := &http.Transport{Proxy: http.ProxyFromEnvironment, TLSClientConfig: osvTLS, DisableCompression: true, DisableKeepAlives: true}
	defer transport.CloseIdleConnections()
	client := http.Client{Transport: transport, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	resp, err := client.Do(req)
	if err != nil {
		need(ctx.Err() == nil, "download timed out")
		fail(3, "HTTPS download failed")
	}
	defer resp.Body.Close()
	need(resp.StatusCode == 200, fmt.Sprintf("HTTP %d", resp.StatusCode))
	size := resp.ContentLength
	need(size > 0 && size <= 1e9, "missing or unacceptable length")
	need(size >= old.Size-old.Size/3, fmt.Sprintf("size %d, previous %d", size, old.Size)+resetHint(path))
	modified, err := http.ParseTime(resp.Header.Get("Last-Modified"))
	need(err == nil && !modified.Before(old.LastModified) && time.Since(modified) >= 0 && time.Since(modified) <= 7*24*time.Hour, "invalid Last-Modified")
	f, err := os.CreateTemp(dir, "download-")
	need(err == nil, "cannot create download")
	defer os.Remove(f.Name())
	// The bucket publishes MD5 for transfer integrity. The local pointer uses SHA-256.
	sha, md := sha256.New(), md5.New()
	n, err := io.Copy(io.MultiWriter(f, sha, md), io.LimitReader(resp.Body, size+1))
	closed := f.Close()
	need(ctx.Err() == nil, "download timed out")
	need(err == nil && closed == nil && n == size, "incomplete download")
	checkMD5(resp.Header.Values("X-Goog-Hash"), md.Sum(nil))
	checkArchive(ctx, f.Name())
	p := pointer{fmt.Sprintf("%x", sha.Sum(nil)), size, modified, time.Now().UTC()}
	need(!p.Checked.Before(modified) && p.Checked.Sub(modified) <= 7*24*time.Hour && ctx.Err() == nil, "expired during verification")
	need(os.Rename(f.Name(), dir+"/"+p.SHA256+".zip") == nil, "cannot save zip")
	need(attempt(func() { atomic(path, encode(p)) }).code == 0, "cannot publish pointer")
	return p
}
