package main

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"
)

var afkHTTPClient = &http.Client{
	Timeout:   3 * time.Second,
	Transport: &http.Transport{Proxy: nil},
}

func afkEventPort() int {
	raw := os.Getenv("AFK_EVENT_PORT")
	if raw == "" {
		return 0
	}
	port, err := strconv.Atoi(raw)
	if err != nil || port <= 0 {
		return 0
	}
	return port
}

func afkEmit(kind string, level string, message string, data map[string]interface{}) {
	port := afkEventPort()
	if port == 0 {
		return
	}
	project := os.Getenv("AFK_PROJECT")
	if project == "" {
		project = "MaaEnd"
	}
	payload := map[string]interface{}{
		"ts":      float64(time.Now().UnixNano()) / 1e9,
		"project": project,
		"run_id":  os.Getenv("AFK_RUN_ID"),
		"kind":    kind,
		"level":   level,
		"message": message,
	}
	if data != nil {
		payload["data"] = data
	}
	body, err := json.Marshal(payload)
	if err != nil {
		return
	}
	host := strings.ToLower(strings.TrimSpace(os.Getenv("AFK_EVENT_HOST")))
	switch host {
	case "127.0.0.1", "localhost":
	case "::1":
		host = "[::1]"
	default:
		host = "127.0.0.1"
	}
	url := "http://" + host + ":" + strconv.Itoa(port) + "/event"
	req, err := http.NewRequest("POST", url, bytes.NewReader(body))
	if err != nil {
		return
	}
	req.Header.Set("Content-Type", "application/json")
	if ptok := os.Getenv("AFK_EVENT_PROJECT_TOKEN"); ptok != "" {
		req.Header.Set("X-AFK-Project-Token", ptok)
	} else if token := os.Getenv("AFK_EVENT_TOKEN"); token != "" {
		req.Header.Set("X-AFK-Token", token)
	}
	resp, err := afkHTTPClient.Do(req)
	if err != nil {
		return
	}
	_, _ = io.Copy(io.Discard, resp.Body)
	_ = resp.Body.Close()
}

var (
	afkStopCh   = make(chan struct{})
	afkStopOnce sync.Once
)

func afkMonitorStop() {
	afkStopOnce.Do(func() {
		close(afkStopCh)
	})
}

func afkMonitorBootstrap() {
	afkEmit("log", "info", "go-service bootstrap", map[string]interface{}{
		"pid":  os.Getpid(),
		"args": os.Args,
	})
}

func afkMonitorStart() {
	afkEmit("start", "info", "go-service started", map[string]interface{}{
		"pid":     os.Getpid(),
		"version": Version,
	})
	go func() {
		ticker := time.NewTicker(20 * time.Second)
		defer ticker.Stop()
		for {
			select {
			case <-afkStopCh:
				return
			case <-ticker.C:
				afkEmit("heartbeat", "debug", "", nil)
			}
		}
	}()
}

var afkPanicOnce sync.Once

func afkMonitorPanic(recovered interface{}) {
	afkPanicOnce.Do(func() {
		afkEmit("error", "error", "go-service panicked", map[string]interface{}{
			"pid":    os.Getpid(),
			"panic":  toAfkString(recovered),
			"source": "go-service",
		})
	})
}

func toAfkString(value interface{}) string {
	if value == nil {
		return "<nil>"
	}
	if s, ok := value.(string); ok {
		return s
	}
	if e, ok := value.(error); ok {
		return e.Error()
	}
	return "<non-string panic>"
}
