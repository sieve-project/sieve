package sieve

import (
	"context"
	"encoding/json"
	"fmt"
	"log"
	"net/http"
	"net/url"
	"reflect"
	"strings"
	"sync"
	"time"
)

// httpDoer is what both *http.Client and client-go's old rest.HTTPClient
// interface provide. This module cannot import client-go: instrumented
// client-go itself imports sieve.client.
type httpDoer interface {
	Do(*http.Request) (*http.Response, error)
}

// discoveredKinds maps "<discovery URL>\x00<plural resource>" to the lowercase
// Kind the API server reports for that resource.
var discoveredKinds sync.Map

const discoveryTimeout = 10 * time.Second

// ResolveResourceType maps the plural REST resource of a client-go Request to
// the lowercase Kind, which is the resource type the cache and informer hooks
// use in resource keys (see getResourceTypeFromObj). It asks the API server's
// discovery endpoint for the request's group version, so irregular plurals
// such as "outboxes" or "ingresses" resolve to "outbox" and "ingress".
//
// request is the client-go *rest.Request and must have a URL() *url.URL
// method. httpClient is how that Request reaches the API server: its
// *rest.RESTClient (whose Client field is an *http.Client) in newer client-go,
// or its rest.HTTPClient in older client-go. apiPath is the request's group
// version path prefix, such as "/apis/apps/v1" or "/api/v1".
//
// Discovery only runs for calls made from an annotated reconcile function,
// because the REST hooks ignore every other call. When discovery is skipped or
// fails, the old drop-the-last-letter conversion is the fallback.
func ResolveResourceType(mode string, request interface{}, httpClient interface{}, apiPath string, resource string) string {
	if resource == "" {
		return ""
	}
	fallback := pluralToSingular(resource)
	if err := loadSieveConfigFromEnv(mode == TEST); err != nil {
		return fallback
	}
	if getMatchedReconcileStackFrame() == UNKNOWN_RECONCILE_FUN {
		return fallback
	}
	kind, err := discoverResourceType(request, httpClient, apiPath, resource)
	if err != nil {
		log.Printf("Sieve resource discovery failed for %s %s, using %q: %v\n", apiPath, resource, fallback, err)
		return fallback
	}
	return kind
}

func discoverResourceType(request interface{}, httpClient interface{}, apiPath string, resource string) (string, error) {
	requestURL, err := urlOfRequest(request)
	if err != nil {
		return "", err
	}
	doer, err := doerOfClient(httpClient)
	if err != nil {
		return "", err
	}
	discoveryURL := *requestURL
	discoveryURL.Path, discoveryURL.RawPath, discoveryURL.RawQuery, discoveryURL.Fragment = apiPath, "", "", ""
	endpoint := discoveryURL.String()
	key := endpoint + "\x00" + resource
	if kind, ok := discoveredKinds.Load(key); ok {
		return kind.(string), nil
	}

	ctx, cancel := context.WithTimeout(context.Background(), discoveryTimeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return "", err
	}
	req.Header.Set("Accept", "application/json")
	resp, err := doer.Do(req)
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return "", fmt.Errorf("discovery returned HTTP %d", resp.StatusCode)
	}
	// A subset of metav1.APIResourceList.
	var resources struct {
		Resources []struct {
			Name string `json:"name"`
			Kind string `json:"kind"`
		} `json:"resources"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&resources); err != nil {
		return "", err
	}
	for _, r := range resources.Resources {
		// Subresources such as "deployments/status" report the Kind of the
		// subresource body, not of the resource.
		if r.Name != "" && r.Kind != "" && !strings.Contains(r.Name, "/") {
			discoveredKinds.Store(endpoint+"\x00"+r.Name, strings.ToLower(r.Kind))
		}
	}
	if kind, ok := discoveredKinds.Load(key); ok {
		return kind.(string), nil
	}
	// Misses are not cached: a CRD may be installed after the operator starts.
	return "", fmt.Errorf("resource is absent from discovery")
}

func urlOfRequest(request interface{}) (u *url.URL, err error) {
	withURL, ok := request.(interface{ URL() *url.URL })
	if !ok {
		return nil, fmt.Errorf("request %T has no URL method", request)
	}
	defer func() {
		if r := recover(); r != nil {
			u, err = nil, fmt.Errorf("request URL panicked: %v", r)
		}
	}()
	u = withURL.URL()
	if u == nil || u.Host == "" {
		return nil, fmt.Errorf("request has no API server URL")
	}
	return u, nil
}

func doerOfClient(httpClient interface{}) (httpDoer, error) {
	if httpClient == nil {
		return nil, fmt.Errorf("no HTTP client")
	}
	if c, ok := httpClient.(*http.Client); ok {
		return defaultHTTPClient(c), nil
	}
	if doer, ok := httpClient.(httpDoer); ok {
		value := reflect.ValueOf(httpClient)
		if value.Kind() == reflect.Ptr && value.IsNil() {
			return nil, fmt.Errorf("nil HTTP client %T", httpClient)
		}
		return doer, nil
	}
	// client-go's *rest.RESTClient keeps its *http.Client in the Client field.
	value := reflect.ValueOf(httpClient)
	if value.Kind() == reflect.Ptr && !value.IsNil() && value.Elem().Kind() == reflect.Struct {
		field := value.Elem().FieldByName("Client")
		if field.IsValid() && field.CanInterface() {
			if c, ok := field.Interface().(*http.Client); ok {
				return defaultHTTPClient(c), nil
			}
		}
	}
	return nil, fmt.Errorf("no HTTP client in %T", httpClient)
}

// defaultHTTPClient mirrors client-go, which sends requests through
// http.DefaultClient when a RESTClient has no Client.
func defaultHTTPClient(c *http.Client) *http.Client {
	if c == nil {
		return http.DefaultClient
	}
	return c
}
