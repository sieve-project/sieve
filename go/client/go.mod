// The module name is fixed: the build copies this module into every
// instrumented operator and Kubernetes checkout as "sieve.client" (wired in
// with a replace directive), and the instrumenter emits imports of that path.
module sieve.client

// The hooks are copied into test subjects built with their own Go toolchain.
go 1.13
