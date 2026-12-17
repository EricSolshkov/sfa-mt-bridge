package main

import (
	"encoding/json"
	"time"

	"github.com/dlclark/regexp2/v2"
)

type request struct {
	Tags             []string
	Include, Exclude *string
}

// Return a mask in original order. Only node names cross the engine boundary.
func filter(input []byte) (result string) {
	defer func() {
		if recover() != nil {
			result = "engine failure"
		}
	}()
	var q request
	if json.Unmarshal(input, &q) != nil {
		return "invalid request"
	}
	var rules [2]*regexp2.Regexp
	names := [2]string{"exclude", "include"}
	for i, pattern := range []*string{q.Exclude, q.Include} {
		if pattern == nil {
			continue
		}
		rx, err := regexp2.Compile(*pattern)
		if err != nil {
			return names[i] + " invalid syntax"
		}
		rx.MatchTimeout = 100 * time.Millisecond
		rules[i] = rx
	}
	mask := make([]byte, len(q.Tags))
	for j, tag := range q.Tags {
		mask[j] = '1'
		for i, rx := range rules {
			if rx == nil {
				continue
			}
			matched, err := rx.MatchString(tag)
			if err != nil {
				return names[i] + " match failed or timed out (100 ms)"
			}
			if matched == (i == 0) {
				mask[j] = '0'
				break
			}
		}
	}
	return string(mask)
}
