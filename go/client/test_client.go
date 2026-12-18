package sieve

import (
	"encoding/json"
	"fmt"
	"log"
	"path"
	"strings"
	"sync"
)

func normalizeRESTListItems(serializedObject []byte) ([]byte, error) {
	var list struct {
		Items json.RawMessage `json:"items"`
	}
	if err := json.Unmarshal(serializedObject, &list); err != nil {
		return nil, fmt.Errorf("decode Kubernetes List: %w", err)
	}
	if len(list.Items) == 0 {
		return nil, fmt.Errorf("decode Kubernetes List: missing items")
	}
	if string(list.Items) == "null" {
		return []byte("[]"), nil
	}
	var items []json.RawMessage
	if err := json.Unmarshal(list.Items, &items); err != nil {
		return nil, fmt.Errorf("decode Kubernetes List items: %w", err)
	}
	return list.Items, nil
}

func NotifyTestBeforeControllerRecv(operationType string, object interface{}) int {
	if err := loadSieveConfigFromEnv(true); err != nil {
		return -1
	}
	if err := initRPCClient(); err != nil {
		return -1
	}
	resourceType := getResourceTypeFromObj(object)
	name, namespace := extractNameNamespaceFromObj(object)
	resourceKey := generateResourceKey(resourceType, namespace, name)
	coverageID := -1
	if request, enabled := testReceipt("receipt-begin", 0, operationType, resourceKey, object); enabled {
		coverageID = notifyTestCoverage(request)
	}
	if !checkKVPairInTriggerObservationPoint(resourceKey, "when", "beforeControllerRecv", false) {
		return coverageID
	}
	jsonObject, err := json.Marshal(object)
	if err != nil {
		printSerializationError(err)
		return -1
	}
	log.Printf("NotifyTestBeforeControllerRecv %s %s %s\n", operationType, resourceKey, string(jsonObject))
	request := &NotifyTestBeforeControllerRecvRequest{
		OperationType: operationType,
		ResourceKey:   resourceKey,
		Object:        string(jsonObject),
		ObservedBy:    informerObserver(object),
	}
	var response Response
	err = rpcClient.Call("TestCoordinator.NotifyTestBeforeControllerRecv", request, &response)
	if err != nil {
		printRPCError(err)
		return -1
	}
	checkResponse(response)
	if coverageID > 0 {
		return coverageID
	}
	return 1
}

func NotifyTestAfterControllerRecv(recvID int, operationType string, object interface{}) {
	if err := loadSieveConfigFromEnv(true); err != nil {
		return
	}
	if err := initRPCClient(); err != nil {
		return
	}
	resourceType := getResourceTypeFromObj(object)
	name, namespace := extractNameNamespaceFromObj(object)
	resourceKey := generateResourceKey(resourceType, namespace, name)
	if recvID > 0 {
		if request, enabled := testReceipt("receipt-end", recvID, operationType, resourceKey, object); enabled {
			defer notifyTestCoverage(request)
		}
	}
	if !checkKVPairInTriggerObservationPoint(resourceKey, "when", "afterControllerRecv", false) {
		return
	}
	jsonObject, err := json.Marshal(object)
	if err != nil {
		printSerializationError(err)
		return
	}
	log.Printf("NotifyTestAfterControllerRecv %s %s %s\n", operationType, resourceKey, string(jsonObject))
	request := &NotifyTestAfterControllerRecvRequest{
		OperationType: operationType,
		ResourceKey:   resourceKey,
		Object:        string(jsonObject),
		ObservedBy:    informerObserver(object),
	}
	var response Response
	err = rpcClient.Call("TestCoordinator.NotifyTestAfterControllerRecv", request, &response)
	if err != nil {
		printRPCError(err)
		return
	}
	checkResponse(response)
}

// Cache identity is needed after deletion of its last object: an empty cache
// still serves Get calls, and those reads must participate in pause injection.
var cacheResourceTypes sync.Map

func NotifyTestCacheObject(store interface{}, object interface{}) {
	if store == nil || object == nil {
		return
	}
	if _, ok := metadataForObject(object); !ok {
		return
	}
	cacheResourceTypes.Store(store, getResourceTypeFromObj(object))
}

func cacheReadResourceKey(key string, items []interface{}, store interface{}) string {
	if len(items) > 0 {
		NotifyTestCacheObject(store, items[0])
	}
	resourceType, ok := cacheResourceTypes.Load(store)
	if !ok {
		return ""
	}
	return path.Join(resourceType.(string), key)
}

// pauseBy optionally confines a cache-read pause to one reconciliation
// function. Other reconcilers can then produce the event that resumes it.
func cacheReadMatchesPause(resource string, reconcileFun string, matchPrefix bool) bool {
	for _, action := range actions["pauseController"] {
		scope, _ := action["pauseScope"].(string)
		if scope != "all" && scope != resource && !(matchPrefix && strings.HasPrefix(scope, resource)) {
			continue
		}
		when, _ := action["pauseAt"].(string)
		if when != "beforeControllerRead" && when != "afterControllerRead" {
			continue
		}
		by, _ := action["pauseBy"].(string)
		if by == "" || by == reconcileFun {
			return true
		}
	}
	return false
}

func NotifyTestBeforeCacheGet(key string, items []interface{}, store interface{}) string {
	if err := loadSieveConfigFromEnv(true); err != nil {
		return ""
	}
	if err := initRPCClient(); err != nil {
		return ""
	}
	reconcileFun := getMatchedReconcileStackFrame()
	if reconcileFun == UNKNOWN_RECONCILE_FUN {
		return ""
	}
	resourceKey := cacheReadResourceKey(key, items, store)
	if resourceKey == "" {
		return ""
	}
	if !cacheReadMatchesPause(resourceKey, reconcileFun, false) {
		return ""
	}
	log.Printf("NotifyTestBeforeCacheGet %s by %s", resourceKey, reconcileFun)
	NotifyTestBeforeCacheGetPause(resourceKey)
	return resourceKey
}

func NotifyTestAfterCacheGet(key string, item interface{}, exists bool, beforeResourceKey string) {
	// The object may disappear while the before-read hook is paused. Pair the
	// hooks using the original key even when the cache now returns NotFound.
	if beforeResourceKey != "" {
		defer NotifyTestAfterCacheGetPause(beforeResourceKey)
	}
	if err := loadSieveConfigFromEnv(true); err != nil {
		return
	}
	if err := initRPCClient(); err != nil {
		return
	}
	reconcileFun := getMatchedReconcileStackFrame()
	if reconcileFun == UNKNOWN_RECONCILE_FUN {
		return
	}
	if beforeResourceKey != "" {
		body, err := json.Marshal(item)
		if err != nil {
			printSerializationError(err)
		} else {
			request := &NotifyTestCacheReadResultRequest{ResourceKey: beforeResourceKey, ReconcileFun: reconcileFun, Object: string(body), Exists: exists}
			var response Response
			if err := rpcClient.Call("TestCoordinator.NotifyTestCacheReadResult", request, &response); err != nil {
				printRPCError(err)
			} else {
				checkResponse(response)
			}
		}
	}
	if !exists {
		return
	}
	resourceKey := path.Join(getResourceTypeFromObj(item), key)
	serializedObj, err := json.Marshal(item)
	if err != nil {
		printSerializationError(err)
		return
	}
	if testCoverageResources[resourceKey] {
		scope := currentLearnInvocation()
		if scope.id == "" || scope.frame != reconcileFun {
			log.Printf("[SIEVE-TRACE-ERROR] test cache read outside invocation %s", reconcileFun)
		} else {
			notifyTestCoverage(NotifyTestCoverageRequest{Kind: "read", Frame: scope.frame, InvocationID: scope.id, InstanceID: scope.instance, ResourceKey: resourceKey, Object: string(serializedObj)})
		}
	}
	if !checkKVPairInTriggerObservationPoint(resourceKey, "when", "afterControllerWrite", false) {
		return
	}
	if !checkKVPairInTriggerObservationPoint(resourceKey, "by", reconcileFun, false) {
		return
	}
	log.Printf("NotifyTestAfterCacheGet %s %s", resourceKey, string(serializedObj))
	request := &NotifyTestAfterControllerGetRequest{
		ResourceKey:  resourceKey,
		ReconcileFun: reconcileFun,
		Object:       string(serializedObj),
	}
	var response Response
	err = rpcClient.Call("TestCoordinator.NotifyTestAfterControllerGet", request, &response)
	if err != nil {
		printRPCError(err)
		return
	}
	checkResponse(response)
}

func NotifyTestBeforeCacheList(items []interface{}) {
	if err := loadSieveConfigFromEnv(true); err != nil {
		return
	}
	if err := initRPCClient(); err != nil {
		return
	}
	reconcileFun := getMatchedReconcileStackFrame()
	if reconcileFun == UNKNOWN_RECONCILE_FUN {
		return
	}
	if len(items) == 0 {
		return
	}
	resourceType := getResourceTypeFromObj(items[0])
	if !cacheReadMatchesPause(resourceType+"/", reconcileFun, true) {
		return
	}
	log.Printf("NotifyTestBeforeCacheList %s", resourceType)
	NotifyTestBeforeCacheListPause(resourceType)
}

func NotifyTestAfterCacheList(items []interface{}, listErr error) {
	if err := loadSieveConfigFromEnv(true); err != nil {
		return
	}
	if err := initRPCClient(); err != nil {
		return
	}
	if listErr != nil {
		return
	}
	if len(items) == 0 {
		return
	}
	reconcileFun := getMatchedReconcileStackFrame()
	if reconcileFun == UNKNOWN_RECONCILE_FUN {
		return
	}
	serializedObjList, err := json.Marshal(items)
	if err != nil {
		printSerializationError(err)
		return
	}
	resourceType := getResourceTypeFromObj(items[0])
	if cacheReadMatchesPause(resourceType+"/", reconcileFun, true) {
		defer NotifyTestAfterCacheListPause(resourceType)
	}
	if !checkKVPairInTriggerObservationPoint(resourceType, "when", "afterControllerWrite", true) {
		return
	}
	if !checkKVPairInTriggerObservationPoint(resourceType, "by", reconcileFun, true) {
		return
	}
	log.Printf("NotifyTestAfterCacheList %s %s", resourceType, string(serializedObjList))
	request := &NotifyTestAfterControllerListRequest{
		ResourceType: resourceType,
		ReconcileFun: reconcileFun,
		ObjectList:   string(serializedObjList),
	}
	var response Response
	err = rpcClient.Call("TestCoordinator.NotifyTestAfterControllerList", request, &response)
	if err != nil {
		printRPCError(err)
		return
	}
	checkResponse(response)
}

func NotifyTestBeforeCacheGetPause(resourceKey string) {
	if !checkKVPairInAction("pauseController", "pauseScope", resourceKey, false) && !checkKVPairInAction("pauseController", "pauseScope", "all", false) {
		return
	}
	if !checkKVPairInAction("pauseController", "pauseAt", "beforeControllerRead", false) && !checkKVPairInAction("pauseController", "pauseAt", "afterControllerRead", false) {
		return
	}
	log.Printf("NotifyTestBeforeCacheGetPause %s\n", resourceKey)
	request := &NotifyTestBeforeControllerReadPauseRequest{
		OperationType: GET,
		ResourceKey:   resourceKey,
	}
	var response Response
	err := rpcClient.Call("TestCoordinator.NotifyTestBeforeControllerReadPause", request, &response)
	if err != nil {
		printRPCError(err)
		return
	}
	checkResponse(response)
}

func NotifyTestAfterCacheGetPause(resourceKey string) {
	if !checkKVPairInAction("pauseController", "pauseScope", resourceKey, false) && !checkKVPairInAction("pauseController", "pauseScope", "all", false) {
		return
	}
	if !checkKVPairInAction("pauseController", "pauseAt", "beforeControllerRead", false) && !checkKVPairInAction("pauseController", "pauseAt", "afterControllerRead", false) {
		return
	}
	log.Printf("NotifyTestAfterCacheGetPause %s\n", resourceKey)
	request := &NotifyTestAfterControllerReadPauseRequest{
		OperationType: GET,
		ResourceKey:   resourceKey,
	}
	var response Response
	err := rpcClient.Call("TestCoordinator.NotifyTestAfterControllerReadPause", request, &response)
	if err != nil {
		printRPCError(err)
		return
	}
	checkResponse(response)
}

func NotifyTestBeforeCacheListPause(resourceType string) {
	if !checkKVPairInAction("pauseController", "pauseScope", resourceType, true) && !checkKVPairInAction("pauseController", "pauseScope", "all", false) {
		return
	}
	if !checkKVPairInAction("pauseController", "pauseAt", "beforeControllerRead", false) && !checkKVPairInAction("pauseController", "pauseAt", "afterControllerRead", false) {
		return
	}
	log.Printf("NotifyTestBeforeCacheListPause %s\n", resourceType)
	request := &NotifyTestBeforeControllerReadPauseRequest{
		OperationType: LIST,
		ResourceType:  resourceType,
	}
	var response Response
	err := rpcClient.Call("TestCoordinator.NotifyTestBeforeControllerReadPause", request, &response)
	if err != nil {
		printRPCError(err)
		return
	}
	checkResponse(response)
}

func NotifyTestAfterCacheListPause(resourceType string) {
	if !checkKVPairInAction("pauseController", "pauseScope", resourceType, true) && !checkKVPairInAction("pauseController", "pauseScope", "all", false) {
		return
	}
	if !checkKVPairInAction("pauseController", "pauseAt", "beforeControllerRead", false) && !checkKVPairInAction("pauseController", "pauseAt", "afterControllerRead", false) {
		return
	}
	log.Printf("NotifyTestAfterCacheListPause %s\n", resourceType)
	request := &NotifyTestAfterControllerReadPauseRequest{
		OperationType: LIST,
		ResourceType:  resourceType,
	}
	var response Response
	err := rpcClient.Call("TestCoordinator.NotifyTestAfterControllerReadPause", request, &response)
	if err != nil {
		printRPCError(err)
		return
	}
	checkResponse(response)
}

func NotifyTestBeforeRestCall(verb string, pathPrefix string, subpath string, namespace string, namespaceSet bool, resourceType string, resourceName string, subresource string, object interface{}) int {
	if err := loadSieveConfigFromEnv(true); err != nil {
		return -1
	}
	if err := initRPCClient(); err != nil {
		return -1
	}
	// NOTE: sometimes the resourceType is empty string, and we skip these cases
	if len(resourceType) == 0 {
		return -1
	}
	reconcileFun := getMatchedReconcileStackFrame()
	if reconcileFun == UNKNOWN_RECONCILE_FUN {
		return -1
	}
	serializedObj, err := json.Marshal(object)
	if err != nil {
		printSerializationError(err)
		return -1
	}
	controllerOperationType := HttpVerbToControllerOperation(verb, resourceName, subresource)
	if controllerOperationType == UNKNOWN {
		log.Println("Unknown operation")
		return -1
	} else if controllerOperationType == GET || controllerOperationType == LIST {
		// Controller reads are observed through the informer cache hooks
		// (NotifyTestBeforeCacheGet/List). Live GET/LIST calls that bypass
		// the cache are not reported to the coordinator.
		log.Println("Get and List not supported in NotifyTestBeforeRestCall yet")
		return 1
	} else {
		resourceKey := generateResourceKeyFromRestCall(verb, resourceType, namespace, resourceName, object)
		defer NotifyTestBeforeControllerWritePause(controllerOperationType, resourceKey)
		if !checkKVPairInTriggerObservationPoint(resourceKey, "when", "beforeControllerWrite", false) {
			return 1
		}
		if !checkKVPairInTriggerObservationPoint(resourceKey, "by", reconcileFun, false) {
			return 1
		}
		log.Printf("NotifyTestBeforeRestWrite %s %s %s %s %s %s\n", verb, resourceKey, reconcileFun, pathPrefix, subpath, string(serializedObj))
		request := &NotifyTestBeforeControllerWriteRequest{
			WriteType:    controllerOperationType,
			ResourceKey:  resourceKey,
			ReconcileFun: reconcileFun,
			Object:       string(serializedObj),
		}
		var response Response
		err = rpcClient.Call("TestCoordinator.NotifyTestBeforeControllerWrite", request, &response)
		if err != nil {
			printRPCError(err)
			return -1
		}
		checkResponse(response)
		return 1
	}
}

func NotifyTestAfterRestCall(controllerOperationID int, verb string, pathPrefix string, subpath string, namespace string, namespaceSet bool, resourceType string, resourceName string, subresource string, object interface{}, serializationErr error, respErr error) {
	if err := loadSieveConfigFromEnv(true); err != nil {
		return
	}
	if controllerOperationID == -1 {
		return
	}
	if serializationErr != nil {
		return
	}
	if respErr != nil {
		return
	}
	if err := initRPCClient(); err != nil {
		return
	}
	// NOTE: sometimes the resourceType is empty string, and we skip these cases
	if len(resourceType) == 0 {
		return
	}
	reconcileFun := getMatchedReconcileStackFrame()
	if reconcileFun == UNKNOWN_RECONCILE_FUN {
		return
	}
	serializedObj, err := json.Marshal(object)
	if err != nil {
		printSerializationError(err)
		return
	}
	controllerOperationType := HttpVerbToControllerOperation(verb, resourceName, subresource)
	if controllerOperationType == UNKNOWN {
		log.Println("Unknown operation")
	} else if controllerOperationType == GET {
		resourceKey := generateResourceKeyFromRestCall(verb, resourceType, namespace, resourceName, object)
		if !checkKVPairInTriggerObservationPoint(resourceKey, "when", "afterControllerWrite", false) {
			return
		}
		if !checkKVPairInTriggerObservationPoint(resourceKey, "by", reconcileFun, false) {
			return
		}
		log.Printf("NotifyTestAfterRestRead %s %s %s %s %s %s\n", verb, resourceKey, reconcileFun, pathPrefix, subpath, string(serializedObj))
		request := &NotifyTestAfterControllerGetRequest{
			ResourceKey:  resourceKey,
			ReconcileFun: reconcileFun,
			Object:       string(serializedObj),
		}
		var response Response
		err = rpcClient.Call("TestCoordinator.NotifyTestAfterControllerGet", request, &response)
		if err != nil {
			printRPCError(err)
			return
		}
		checkResponse(response)
	} else if controllerOperationType == LIST {
		resourceType = pluralToSingular(resourceType)
		if !checkKVPairInTriggerObservationPoint(resourceType, "when", "afterControllerWrite", true) {
			return
		}
		if !checkKVPairInTriggerObservationPoint(resourceType, "by", reconcileFun, true) {
			return
		}
		serializedItems, err := normalizeRESTListItems(serializedObj)
		if err != nil {
			printSerializationError(err)
			return
		}
		log.Printf("NotifyTestAfterRestList %s %s", resourceType, string(serializedItems))
		request := &NotifyTestAfterControllerListRequest{
			ResourceType: resourceType,
			ReconcileFun: reconcileFun,
			ObjectList:   string(serializedItems),
		}
		var response Response
		err = rpcClient.Call("TestCoordinator.NotifyTestAfterControllerList", request, &response)
		if err != nil {
			printRPCError(err)
			return
		}
		checkResponse(response)
	} else {
		resourceKey := generateResourceKeyFromRestCall(verb, resourceType, namespace, resourceName, object)
		defer NotifyTestAfterControllerWritePause(controllerOperationType, resourceKey)
		if !checkKVPairInTriggerObservationPoint(resourceKey, "when", "afterControllerWrite", false) {
			return
		}
		if !checkKVPairInTriggerObservationPoint(resourceKey, "by", reconcileFun, false) {
			return
		}
		log.Printf("NotifyTestAfterRestWrite %s %s %s %s %s %s\n", verb, resourceKey, reconcileFun, pathPrefix, subpath, string(serializedObj))
		request := &NotifyTestAfterControllerWriteRequest{
			WriteType:    controllerOperationType,
			ReconcileFun: reconcileFun,
			ResourceKey:  resourceKey,
			Object:       string(serializedObj),
		}
		var response Response
		err = rpcClient.Call("TestCoordinator.NotifyTestAfterControllerWrite", request, &response)
		if err != nil {
			printRPCError(err)
			return
		}
		checkResponse(response)
	}
}

func NotifyTestBeforeControllerWritePause(writeType string, resourceKey string) {
	// NOTE: assume the caller has checked the config and created the client
	if !checkKVPairInAction("pauseController", "pauseScope", resourceKey, false) {
		return
	}
	if !checkKVPairInAction("pauseController", "pauseAt", "beforeControllerWrite", false) && !checkKVPairInAction("pauseController", "pauseAt", "afterControllerWrite", false) {
		return
	}
	log.Printf("NotifyTestBeforeControllerWritePause %s %s\n", writeType, resourceKey)
	request := &NotifyTestBeforeControllerWritePauseRequest{
		WriteType:   writeType,
		ResourceKey: resourceKey,
	}
	var response Response
	err := rpcClient.Call("TestCoordinator.NotifyTestBeforeControllerWritePause", request, &response)
	if err != nil {
		printRPCError(err)
		return
	}
	checkResponse(response)
}

func NotifyTestAfterControllerWritePause(writeType string, resourceKey string) {
	// NOTE: assume the caller has checked the config and created the client
	if !checkKVPairInAction("pauseController", "pauseScope", resourceKey, false) {
		return
	}
	if !checkKVPairInAction("pauseController", "pauseAt", "beforeControllerWrite", false) && !checkKVPairInAction("pauseController", "pauseAt", "afterControllerWrite", false) {
		return
	}
	log.Printf("NotifyTestAfterControllerWritePause %s %s\n", writeType, resourceKey)
	request := &NotifyTestAfterControllerWritePauseRequest{
		WriteType:   writeType,
		ResourceKey: resourceKey,
	}
	var response Response
	err := rpcClient.Call("TestCoordinator.NotifyTestAfterControllerWritePause", request, &response)
	if err != nil {
		printRPCError(err)
		return
	}
	checkResponse(response)
}

func NotifyTestBeforeAnnotatedAPICall(moduleName string, filePath string, receiverType string, funName string) int {
	if err := loadSieveConfigFromEnv(true); err != nil {
		return -1
	}
	if err := initRPCClient(); err != nil {
		return -1
	}
	if !checkKVPairInAnnotatedAPICallTriggerCondition(receiverType + funName) {
		return -1
	}
	reconcileFun := getMatchedReconcileStackFrame()
	log.Printf("NotifyTestBeforeAnnotatedAPICall %s %s %s %s\n", moduleName, filePath, receiverType, funName)
	request := &NotifyTestBeforeAnnotatedAPICallRequest{
		ModuleName:   moduleName,
		FilePath:     filePath,
		ReceiverType: receiverType,
		FunName:      funName,
		ReconcileFun: reconcileFun,
	}
	var response Response
	err := rpcClient.Call("TestCoordinator.NotifyTestBeforeAnnotatedAPICall", request, &response)
	if err != nil {
		printRPCError(err)
		return -1
	}
	checkResponse(response)
	return 1
}

func NotifyTestAfterAnnotatedAPICall(invocationID int, moduleName string, filePath string, receiverType string, funName string) {
	if err := loadSieveConfigFromEnv(true); err != nil {
		return
	}
	if err := initRPCClient(); err != nil {
		return
	}
	if !checkKVPairInAnnotatedAPICallTriggerCondition(receiverType + funName) {
		return
	}
	reconcileFun := getMatchedReconcileStackFrame()
	log.Printf("NotifyTestAfterAnnotatedAPICall %s %s %s %s\n", moduleName, filePath, receiverType, funName)
	request := &NotifyTestAfterAnnotatedAPICallRequest{
		ModuleName:   moduleName,
		FilePath:     filePath,
		ReceiverType: receiverType,
		FunName:      funName,
		ReconcileFun: reconcileFun,
	}
	var response Response
	err := rpcClient.Call("TestCoordinator.NotifyTestAfterAnnotatedAPICall", request, &response)
	if err != nil {
		printRPCError(err)
		return
	}
	checkResponse(response)
}

func NotifyTestBeforeAPIServerRecv(eventType, key string, object interface{}) {
	// Baseline objects may be created before the Sieve configuration arrives.
	// Record them even though fault coordination is not initialized yet.
	LogAPIEvent(eventType, key, object)
	if err := loadSieveConfigFromConfigMap(eventType, key, object, true); err != nil {
		return
	}
	if err := initRPCClient(); err != nil {
		return
	}
	if err := initAPIServerHostName(); err != nil {
		return
	}
	resourceType := getResourceTypeFromObj(object)
	namespace, name, err := getResourceNamespaceNameFromAPIKey(key)
	if err != nil {
		return
	}
	resourceKey := generateResourceKey(resourceType, namespace, name)
	// A pause target needs callbacks even when its triggers observe other resources.
	if !checkKVPairInTriggerObservationPoint(resourceKey, "when", "beforeAPIServerRecv", false) &&
		!checkKVPairInAction("pauseAPIServer", "pauseScope", resourceKey, false) &&
		!checkKVPairInAction("pauseAPIServer", "pauseScope", "all", false) {
		return
	}
	jsonObject, err := json.Marshal(object)
	if err != nil {
		printSerializationError(err)
		return
	}
	log.Printf("NotifyTestBeforeAPIServerRecv %s %s %s\n", eventType, resourceKey, string(jsonObject))
	request := &NotifyTestBeforeAPIServerRecvRequest{
		APIServerHostname: apiserverHostname,
		OperationType:     eventType,
		ResourceKey:       resourceKey,
		Object:            string(jsonObject),
	}
	var response Response
	err = rpcClient.Call("TestCoordinator.NotifyTestBeforeAPIServerRecv", request, &response)
	if err != nil {
		printRPCError(err)
		return
	}
	checkResponse(response)
}

func NotifyTestAfterAPIServerRecv(eventType, key string, object interface{}) {
	if err := loadSieveConfigFromConfigMap(eventType, key, object, true); err != nil {
		return
	}
	if err := initRPCClient(); err != nil {
		return
	}
	if err := initAPIServerHostName(); err != nil {
		return
	}
	resourceType := getResourceTypeFromObj(object)
	namespace, name, err := getResourceNamespaceNameFromAPIKey(key)
	if err != nil {
		return
	}
	resourceKey := generateResourceKey(resourceType, namespace, name)
	if !checkKVPairInTriggerObservationPoint(resourceKey, "when", "afterAPIServerRecv", false) {
		return
	}
	jsonObject, err := json.Marshal(object)
	if err != nil {
		printSerializationError(err)
		return
	}
	log.Printf("NotifyTestAfterAPIServerRecv %s %s %s\n", eventType, resourceKey, string(jsonObject))
	request := &NotifyTestAfterAPIServerRecvRequest{
		APIServerHostname: apiserverHostname,
		OperationType:     eventType,
		ResourceKey:       resourceKey,
		Object:            string(jsonObject),
	}
	var response Response
	err = rpcClient.Call("TestCoordinator.NotifyTestAfterAPIServerRecv", request, &response)
	if err != nil {
		printRPCError(err)
		return
	}
	checkResponse(response)
}
