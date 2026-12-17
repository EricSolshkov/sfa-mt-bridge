package main

/*
#include <stdlib.h>
*/
import "C"
import "unsafe"

//export YuuFilter
func YuuFilter(input *C.char) *C.char {
	return C.CString(filter([]byte(C.GoString(input))))
}

//export YuuFree
func YuuFree(p unsafe.Pointer) { C.free(p) }
func main()                    {}
