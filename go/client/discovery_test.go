package sieve

import (
	"net/http"
	"net/http/httptest"
	"net/url"
	"reflect"
	"runtime"
	"sync/atomic"
	"testing"
)

// fakeRESTClient and fakeRequest have the shape of client-go's *rest.RESTClient
// and *rest.Request as far as ResolveResourceType looks at them.
type fakeRESTClient struct {
	Client *http.Client
}

type fakeRequest struct {
	url *url.URL
}

func (r *fakeRequest) URL() *url.URL { return r.url }

// fakeHTTPClient is the old client-go rest.HTTPClient interface.
type fakeHTTPClient struct {
	client *http.Client
}

func (c fakeHTTPClient) Do(req *http.Request) (*http.Response, error) { return c.client.Do(req) }

func withAnnotatedReconcile(t *testing.T, frame string) {
	previousConfig, previousFrames := config, annotatedReconcileFunctions
	config = map[string]interface{}{}
	annotatedReconcileFunctions = map[string]interface{}{frame: true}
	t.Cleanup(func() { config, annotatedReconcileFunctions = previousConfig, previousFrames })
}

func discoveryServer(t *testing.T, requests *int32, bodies map[string]string) (*httptest.Server, *fakeRequest) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(requests, 1)
		if r.URL.RawQuery != "" || r.Header.Get("Accept") != "application/json" {
			t.Errorf("unexpected discovery request %s, Accept=%q", r.URL, r.Header.Get("Accept"))
		}
		body, ok := bodies[r.URL.Path]
		if !ok {
			http.Error(w, "forbidden", http.StatusForbidden)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.Write([]byte(body))
	}))
	t.Cleanup(server.Close)
	u, err := url.Parse(server.URL + "/prefix/apis/outbox.example/v1/namespaces/default/outboxes/example/status?timeout=1s")
	if err != nil {
		t.Fatal(err)
	}
	return server, &fakeRequest{url: u}
}

func TestResolveResourceTypeUsesDiscoveredKind(t *testing.T) {
	withAnnotatedReconcile(t, runtime.FuncForPC(reflect.ValueOf(TestResolveResourceTypeUsesDiscoveredKind).Pointer()).Name())
	var requests int32
	server, request := discoveryServer(t, &requests, map[string]string{
		"/prefix/apis/outbox.example/v1": `{"resources":[
			{"name":"outboxes","singularName":"outbox","kind":"Outbox"},
			{"name":"outboxes/status","singularName":"","kind":"Outbox"},
			{"name":"people","singularName":"person","kind":"Person"},
			{"name":"mongodbcommunity","singularName":"mongodbcommunity","kind":"MongoDBCommunity"}]}`,
		"/prefix/apis/networking.k8s.io/v1": `{"resources":[{"name":"ingresses","singularName":"ingress","kind":"Ingress"}]}`,
		"/prefix/apis/other.example/v1":     `{"resources":[{"name":"outboxes","kind":"OtherOutbox"}]}`,
		"/prefix/api/v1":                    `{"resources":[{"name":"endpoints","singularName":"endpoints","kind":"Endpoints"},{"name":"secrets","kind":"Secret"}]}`,
	})
	restClient := &fakeRESTClient{Client: server.Client()}

	cases := []struct{ apiPath, plural, want string }{
		{"/prefix/apis/outbox.example/v1", "outboxes", "outbox"},
		{"/prefix/apis/outbox.example/v1", "people", "person"},
		{"/prefix/apis/outbox.example/v1", "mongodbcommunity", "mongodbcommunity"},
		{"/prefix/apis/networking.k8s.io/v1", "ingresses", "ingress"},
		{"/prefix/apis/other.example/v1", "outboxes", "otheroutbox"},
		{"/prefix/api/v1", "endpoints", "endpoints"},
		{"/prefix/api/v1", "secrets", "secret"},
	}
	for _, mode := range []string{LEARN, TEST} {
		for _, c := range cases {
			if got := ResolveResourceType(mode, request, restClient, c.apiPath, c.plural); got != c.want {
				t.Errorf("%s %s%s: got %q, want %q", mode, c.apiPath, c.plural, got, c.want)
			}
		}
	}
	if got := atomic.LoadInt32(&requests); got != 4 {
		t.Errorf("discovery is not cached per group version: %d requests, want 4", got)
	}

	// The REST key now matches the key the cache hooks build from the object.
	object := &testObject{Object: map[string]interface{}{"kind": "Outbox", "metadata": map[string]interface{}{"name": "example", "namespace": "default"}}}
	resourceType := ResolveResourceType(TEST, request, restClient, "/prefix/apis/outbox.example/v1", "outboxes")
	want := generateResourceKey(getResourceTypeFromObj(object), "default", "example")
	for _, verb := range []string{HTTP_GET, HTTP_POST, HTTP_PUT, HTTP_PATCH, HTTP_DELETE} {
		if got := generateResourceKeyFromRestCall(verb, resourceType, "default", "example", object); got != want || got != "outbox/default/example" {
			t.Errorf("%s key %q, want %q", verb, got, want)
		}
	}
}

func TestResolveResourceTypeWithOldClientGoHTTPClient(t *testing.T) {
	withAnnotatedReconcile(t, runtime.FuncForPC(reflect.ValueOf(TestResolveResourceTypeWithOldClientGoHTTPClient).Pointer()).Name())
	var requests int32
	server, request := discoveryServer(t, &requests, map[string]string{
		"/prefix/apis/outbox.example/v1": `{"resources":[{"name":"outboxes","kind":"Outbox"}]}`,
	})
	for _, client := range []interface{}{fakeHTTPClient{client: server.Client()}, server.Client()} {
		if got := ResolveResourceType(LEARN, request, client, "/prefix/apis/outbox.example/v1", "outboxes"); got != "outbox" {
			t.Errorf("client %T: got %q, want outbox", client, got)
		}
	}
}

func TestResolveResourceTypeFallsBackWithoutDiscovery(t *testing.T) {
	frame := runtime.FuncForPC(reflect.ValueOf(TestResolveResourceTypeFallsBackWithoutDiscovery).Pointer()).Name()
	withAnnotatedReconcile(t, frame)
	var requests int32
	server, request := discoveryServer(t, &requests, map[string]string{})
	restClient := &fakeRESTClient{Client: server.Client()}

	// Discovery forbidden, no URL, no HTTP client: keep the old conversion.
	if got := ResolveResourceType(TEST, request, restClient, "/prefix/apis/outbox.example/v1", "outboxes"); got != "outboxe" {
		t.Errorf("forbidden discovery: got %q, want outboxe", got)
	}
	if got := ResolveResourceType(TEST, struct{}{}, restClient, "/prefix/apis/outbox.example/v1", "outboxes"); got != "outboxe" {
		t.Errorf("request without URL: got %q, want outboxe", got)
	}
	if got := ResolveResourceType(TEST, request, nil, "/prefix/apis/outbox.example/v1", "outboxes"); got != "outboxe" {
		t.Errorf("no HTTP client: got %q, want outboxe", got)
	}
	var nilRESTClient *fakeRESTClient
	if got := ResolveResourceType(TEST, request, nilRESTClient, "/prefix/apis/outbox.example/v1", "outboxes"); got != "outboxe" {
		t.Errorf("nil RESTClient: got %q, want outboxe", got)
	}
	if got := ResolveResourceType(TEST, request, restClient, "/prefix/apis/outbox.example/v1", ""); got != "" {
		t.Errorf("empty resource: got %q", got)
	}
	if got := atomic.LoadInt32(&requests); got != 1 {
		t.Errorf("got %d discovery requests, want 1", got)
	}

	// Calls outside an annotated reconcile are ignored by the hooks, so they
	// never trigger discovery.
	annotatedReconcileFunctions = map[string]interface{}{frame + "Elsewhere": true}
	if got := ResolveResourceType(TEST, request, restClient, "/prefix/apis/outbox.example/v1", "outboxes"); got != "outboxe" {
		t.Errorf("outside reconcile: got %q, want outboxe", got)
	}
	if got := atomic.LoadInt32(&requests); got != 1 {
		t.Errorf("discovery ran outside a reconcile: %d requests", got)
	}
}

func TestResolveResourceTypeRetriesMissingResources(t *testing.T) {
	withAnnotatedReconcile(t, runtime.FuncForPC(reflect.ValueOf(TestResolveResourceTypeRetriesMissingResources).Pointer()).Name())
	var installed int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if atomic.LoadInt32(&installed) == 0 {
			w.Write([]byte(`{"resources":[]}`))
			return
		}
		w.Write([]byte(`{"resources":[{"name":"outboxes","kind":"Outbox"}]}`))
	}))
	defer server.Close()
	u, _ := url.Parse(server.URL)
	request, restClient := &fakeRequest{url: u}, &fakeRESTClient{Client: server.Client()}

	// A CRD installed after the operator starts is found on the next call.
	if got := ResolveResourceType(TEST, request, restClient, "/apis/outbox.example/v1", "outboxes"); got != "outboxe" {
		t.Errorf("before the CRD exists: got %q, want outboxe", got)
	}
	atomic.StoreInt32(&installed, 1)
	if got := ResolveResourceType(TEST, request, restClient, "/apis/outbox.example/v1", "outboxes"); got != "outbox" {
		t.Errorf("after the CRD exists: got %q, want outbox", got)
	}
}
