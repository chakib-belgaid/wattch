package io.github.chakibbelgaid.wattch;

import java.util.ArrayList;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** The tagged phases of one meter run, in order. */
public record EnergyTrace(List<EnergySample> samples) implements Iterable<EnergySample> {

    public EnergyTrace {
        samples = List.copyOf(samples);
    }

    @Override
    public Iterator<EnergySample> iterator() {
        return samples.iterator();
    }

    public int size() {
        return samples.size();
    }

    public boolean isEmpty() {
        return samples.isEmpty();
    }

    public EnergySample get(int index) {
        return samples.get(index);
    }

    /** Sum of every phase's {@link EnergySample#totalJoules()}. */
    public double totalJoules() {
        double total = 0.0;
        for (EnergySample sample : samples) {
            total += sample.totalJoules();
        }
        return total;
    }

    /**
     * JSON with the keys of pywattch's {@code EnergyTrace.to_dict()}:
     * {@code samples[{tag, duration_s, energy_joules, estimated_energy_joules,
     * total_joules}]} and {@code total_joules}.
     */
    public String toJson() {
        List<Object> jsonSamples = new ArrayList<>();
        for (EnergySample sample : samples) {
            Map<String, Object> jsonSample = new LinkedHashMap<>();
            jsonSample.put("tag", sample.tag());
            jsonSample.put("duration_s", sample.durationSeconds());
            jsonSample.put("energy_joules", new LinkedHashMap<String, Object>(sample.energy()));
            jsonSample.put("estimated_energy_joules", new LinkedHashMap<String, Object>(sample.estimatedEnergy()));
            jsonSample.put("total_joules", sample.totalJoules());
            jsonSamples.add(jsonSample);
        }
        Map<String, Object> json = new LinkedHashMap<>();
        json.put("samples", jsonSamples);
        json.put("total_joules", totalJoules());
        return Json.write(json);
    }
}
