package main

import (
	"flag"
	"fmt"
	"log"
	"os"
	"path"
)

// verbose enables per-file progress lines; set with -v.
var verbose bool

func progress(file string) {
	if verbose {
		fmt.Printf("instrumenting %s\n", file)
	}
}

func instrumentKubernetesForTest(k8s_filepath string) {
	watchCacheGoFile := path.Join(k8s_filepath, "staging", "src", "k8s.io", "apiserver", "pkg", "storage", "cacher", "watch_cache.go")
	progress(watchCacheGoFile)
	instrumentWatchCacheGoForAll(watchCacheGoFile, watchCacheGoFile, "Test", true, true)
}

func instrumentKubernetesForLearn(k8s_filepath string) {
	watchCacheGoFile := path.Join(k8s_filepath, "staging", "src", "k8s.io", "apiserver", "pkg", "storage", "cacher", "watch_cache.go")
	progress(watchCacheGoFile)
	instrumentWatchCacheGoForAll(watchCacheGoFile, watchCacheGoFile, "Learn", true, false)
}

func instrumentControllerForLearn(config InstrumentationConfig) {
	applicationFilePath := config.ApplicationPath
	clientGoPath := config.ClientGoPath
	reconcileFunctions := config.ReconcileFunctions
	apis := config.APIs

	sharedInformerGoFile := path.Join(clientGoPath, "tools", "cache", "shared_informer.go")
	progress(sharedInformerGoFile)
	instrumentSharedInformerGoForAll(sharedInformerGoFile, sharedInformerGoFile, "Learn")

	requestGoFile := path.Join(clientGoPath, "rest", "request.go")
	progress(requestGoFile)
	instrumentRequestGoForAll(requestGoFile, requestGoFile, "Learn")

	storeGoFile := path.Join(clientGoPath, "tools", "cache", "store.go")
	progress(storeGoFile)
	instrumentStoreGoForAll(storeGoFile, storeGoFile, "Learn")

	for filePath, stackFrame := range reconcileFunctions {
		source_file_to_instrument := path.Join(applicationFilePath, filePath)
		pkg, recvType, funName, err := reconcileTarget(stackFrame)
		if err != nil {
			panic(err)
		}
		progress(source_file_to_instrument)
		instrumentAnnotatedReconcile(source_file_to_instrument, source_file_to_instrument, pkg, funName, recvType, stackFrame, "Learn")
	}

	for _, api_to_instrument := range apis {
		module, filePath, pkg, funName, recvType := api_to_instrument.Module, api_to_instrument.FilePath, api_to_instrument.Package, api_to_instrument.Function, api_to_instrument.ReceiverType
		customizedImportMap := api_to_instrument.ImportMap
		source_file_to_instrument := path.Join(applicationFilePath, "sieve-dependency", "src", module, filePath)
		progress(source_file_to_instrument)
		instrumentAnnotatedAPI(source_file_to_instrument, source_file_to_instrument, module, filePath, pkg, funName, recvType, "Learn", customizedImportMap, true)
	}
}

func instrumentControllerForTest(config InstrumentationConfig) {
	clientGoPath := config.ClientGoPath
	applicationFilePath := config.ApplicationPath
	apis := config.APIs

	requestGoFile := path.Join(clientGoPath, "rest", "request.go")
	progress(requestGoFile)
	instrumentRequestGoForAll(requestGoFile, requestGoFile, "Test")

	sharedInformerGoFile := path.Join(clientGoPath, "tools", "cache", "shared_informer.go")
	progress(sharedInformerGoFile)
	instrumentSharedInformerGoForAll(sharedInformerGoFile, sharedInformerGoFile, "Test")

	storeGoFile := path.Join(clientGoPath, "tools", "cache", "store.go")
	progress(storeGoFile)
	instrumentStoreGoForAll(storeGoFile, storeGoFile, "Test")
	for filePath, stackFrame := range config.ReconcileFunctions {
		source := path.Join(applicationFilePath, filePath)
		pkg, receiver, function, err := reconcileTarget(stackFrame)
		if err != nil {
			panic(err)
		}
		instrumentAnnotatedReconcile(source, source, pkg, function, receiver, stackFrame, "Test")
	}

	for _, api_to_instrument := range apis {
		module, filePath, pkg, funName, recvType := api_to_instrument.Module, api_to_instrument.FilePath, api_to_instrument.Package, api_to_instrument.Function, api_to_instrument.ReceiverType
		customizedImportMap := api_to_instrument.ImportMap
		source_file_to_instrument := path.Join(applicationFilePath, "sieve-dependency", "src", module, filePath)
		progress(source_file_to_instrument)
		instrumentAnnotatedAPI(source_file_to_instrument, source_file_to_instrument, module, filePath, pkg, funName, recvType, "Test", customizedImportMap, true)
	}
}

func main() {
	flags := flag.NewFlagSet(os.Args[0], flag.ExitOnError)
	flags.BoolVar(&verbose, "v", false, "print each file as it is instrumented")
	flags.Usage = func() {
		fmt.Fprintln(flags.Output(), "usage: sieve-instrumenter [-v] config.json")
		flags.PrintDefaults()
	}
	flags.Parse(os.Args[1:])
	if flags.NArg() != 1 {
		log.Fatal("usage: sieve-instrumenter [-v] config.json")
	}
	config, err := readConfig(flags.Arg(0))
	if err != nil {
		log.Fatal(err)
	}
	if config.Mode == VANILLA {
		return
	}
	if config.Project == "kubernetes" {
		if config.Mode == LEARN {
			instrumentKubernetesForLearn(config.KubernetesPath)
		} else {
			instrumentKubernetesForTest(config.KubernetesPath)
		}
	} else {
		if config.Mode == LEARN {
			instrumentControllerForLearn(config)
		} else {
			instrumentControllerForTest(config)
		}
	}
}
