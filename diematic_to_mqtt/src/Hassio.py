#!/usr/bin/env python
# -*- coding: utf-8 -*-

import logging,json

#This class allow to interface with Home Assistant through the MQTT Discovery Protocol
class Hassio:

	def __init__(self,mqttClient,topicRoot,clientId,discovery_prefix):
		
		#logger
		self.logger = logging.getLogger(__name__);
		#attribute init
		self.availabilityTopic=None;
		#mqttClient instance ref saving
		self.mqtt=mqttClient;
		self.topicRoot=topicRoot;
		self.clientId=clientId;
		self.discovery_prefix=discovery_prefix;
		self.device = {
			"identifiers": [""],
			"manufacturer": "",
			"name": ""
		}
		
	def setDevice(self,manufacturer,name,id):
		self.device = {
			"identifiers": id,
			"manufacturer": manufacturer,
			"name": name
		}
	
	def availabilityInfo(self,shortTopic,payload_available,payload_not_available):
		#availability info saving
		
		self.availabilityTopic=self.topicRoot+'/'+shortTopic;
		self.payload_available=payload_available;
		self.payload_not_available=payload_not_available;
	
	def addSensor(self,object_id,name,deviceClass,shortStateTopic,valueTemplate,unit_of_measurement,shortAvailabilityTopic=None,jsonAttributes=False,keepStateOffline=False):
		#build discovery topic
		discoveryTopic=self.discovery_prefix+'/sensor/'+self.clientId+'/'+object_id+'/config';
		#build discovery message payload
		payload={"name":name};
		payload["default_entity_id"]='sensor.'+object_id;
		payload["unique_id"]=self.clientId+'.'+object_id;
		if (deviceClass is not None):
			payload["device_class"]=deviceClass;
		payload["state_topic"]=self.topicRoot+'/'+shortStateTopic;
		if jsonAttributes:
			payload["json_attributes_topic"]=payload["state_topic"];
			payload["entity_category"]="diagnostic";
		if (valueTemplate is not None):
			payload["value_template"]=valueTemplate;
		if not keepStateOffline:
			payload["availability_topic"]=self.availabilityTopic;
			payload["payload_available"]=self.payload_available;
			payload["payload_not_available"]=self.payload_not_available;
		if shortAvailabilityTopic is not None:
			for key in ('availability_topic', 'payload_available', 'payload_not_available'):
				payload.pop(key, None)
			payload['availability'] = [
				{"topic": self.availabilityTopic, "payload_available": self.payload_available, "payload_not_available": self.payload_not_available},
				{"topic": self.topicRoot + '/' + shortAvailabilityTopic, "payload_available": self.payload_available, "payload_not_available": self.payload_not_available}]
			payload['availability_mode'] = 'all'
		if (unit_of_measurement is not None):
			payload["unit_of_measurement"]=unit_of_measurement;
		payload['device'] = self.device
		#send discovery message
		self.mqtt.publish(discoveryTopic,json.dumps(payload),1,False);

	def addBinarySensor(self,object_id,name,deviceClass,shortStateTopic,payload_on,payload_off,enabled_by_default=False,shortAvailabilityTopic=None):
		#build discovery topic
		discoveryTopic=self.discovery_prefix+'/binary_sensor/'+self.clientId+'/'+object_id+'/config';
		#build discovery message payload
		payload={"name":name};
		payload["default_entity_id"]='binary_sensor.'+object_id;
		payload["unique_id"]=self.clientId+'.'+object_id;
		if (deviceClass is not None):
			payload["device_class"]=deviceClass;
		payload["state_topic"]=self.topicRoot+'/'+shortStateTopic;
		payload["payload_on"]=payload_on;
		payload["payload_off"]=payload_off;
		payload["availability_topic"]=self.availabilityTopic;
		payload["payload_available"]=self.payload_available;
		payload["payload_not_available"]=self.payload_not_available;
		payload["enabled_by_default"]=enabled_by_default;
		if shortAvailabilityTopic is not None:
			for key in ('availability_topic', 'payload_available', 'payload_not_available'):
				payload.pop(key, None)
			payload["availability"] = [
				{"topic": self.availabilityTopic, "payload_available": self.payload_available, "payload_not_available": self.payload_not_available},
				{"topic": self.topicRoot + '/' + shortAvailabilityTopic, "payload_available": self.payload_available, "payload_not_available": self.payload_not_available}
			]
			payload["availability_mode"] = "all"
		payload['device'] = self.device
		#send discovery message
		self.mqtt.publish(discoveryTopic,json.dumps(payload),1,False);
	
	def addNumber(self,object_id,name,shortStateTopic,shortCommandTopic,min,max,step,unit_of_measurement,shortAvailabilityTopic=None):
		#build discovery topic
		discoveryTopic=self.discovery_prefix+'/number/'+self.clientId+'/'+object_id+'/config';
		#build discovery message payload
		payload={"name":name};
		payload["default_entity_id"]='number.'+object_id;
		payload["unique_id"]=self.clientId+'.'+object_id;
		payload["state_topic"]=self.topicRoot+'/'+shortStateTopic;
		payload["command_topic"]=self.topicRoot+'/'+shortCommandTopic;
		payload["availability_topic"]=self.availabilityTopic;
		payload["payload_available"]=self.payload_available;
		payload["payload_not_available"]=self.payload_not_available;
		payload["qos"]=2;
		payload["min"]=min;
		payload["max"]=max;
		payload["step"]=step;
		if shortAvailabilityTopic is not None:
			for key in ('availability_topic', 'payload_available', 'payload_not_available'):
				payload.pop(key, None)
			payload['availability'] = [
				{"topic": self.availabilityTopic, "payload_available": self.payload_available, "payload_not_available": self.payload_not_available},
				{"topic": self.topicRoot + '/' + shortAvailabilityTopic, "payload_available": self.payload_available, "payload_not_available": self.payload_not_available}]
			payload['availability_mode'] = 'all'
			payload['retain'] = False
			payload['optimistic'] = False
		if (unit_of_measurement is not None):
			payload["unit_of_measurement"]=unit_of_measurement;
		payload['device'] = self.device
		#send discovery message
		self.mqtt.publish(discoveryTopic,json.dumps(payload),1,False);
		
	def addSelect(self,object_id,name,shortStateTopic,shortCommandTopic,options):
		#build discovery topic
		discoveryTopic=self.discovery_prefix+'/select/'+self.clientId+'/'+object_id+'/config';
		#build discovery message payload
		payload={"name":name};
		payload["default_entity_id"]='select.'+object_id;
		payload["unique_id"]=self.clientId+'.'+object_id;
		payload["state_topic"]=self.topicRoot+'/'+shortStateTopic;
		payload["command_topic"]=self.topicRoot+'/'+shortCommandTopic;
		payload["availability_topic"]=self.availabilityTopic;
		payload["payload_available"]=self.payload_available;
		payload["payload_not_available"]=self.payload_not_available;
		payload["qos"]=2;
		payload["options"]=options;
		payload['device'] = self.device
		#send discovery message
		self.mqtt.publish(discoveryTopic,json.dumps(payload),1,False);	

	def addSwitch(self,object_id,name,shortStateTopic,shortCommandTopic,payload_off,payload_on):
		#build discovery topic
		discoveryTopic=self.discovery_prefix+'/switch/'+self.clientId+'/'+object_id+'/config';
		#build discovery message payload
		payload={"name":name};
		payload["default_entity_id"]='switch.'+object_id;
		payload["unique_id"]=self.clientId+'.'+object_id;
		if (shortStateTopic is not None):
			payload["state_topic"]=self.topicRoot+'/'+shortStateTopic;
		payload["command_topic"]=self.topicRoot+'/'+shortCommandTopic;
		payload["availability_topic"]=self.availabilityTopic;
		payload["payload_available"]=self.payload_available;
		payload["payload_not_available"]=self.payload_not_available;
		payload["payload_off"]=payload_off;
		payload["payload_on"]=payload_on;		
		payload["qos"]=2;
		payload['device'] = self.device
		#send discovery message
		self.mqtt.publish(discoveryTopic,json.dumps(payload),1,False);

	def addClimate(self, object_id, name, shortCurrentTempTopic, shortTargetTempTopic, shortCommandTopic, minTemp, maxTemp, step):
		# MQTT Discovery only: this method does not command the boiler.
		discoveryTopic = self.discovery_prefix + '/climate/' + self.clientId + '/' + object_id + '/config'
		payload = {
			'name': name,
			'default_entity_id': 'climate.' + object_id,
			'unique_id': self.clientId + '.' + object_id,
			'current_temperature_topic': self.topicRoot + '/' + shortCurrentTempTopic,
			'temperature_state_topic': self.topicRoot + '/' + shortTargetTempTopic,
			'temperature_command_topic': self.topicRoot + '/' + shortCommandTopic,
			'temperature_unit': 'C',
			'min_temp': minTemp,
			'max_temp': maxTemp,
			'temp_step': step,
			# Display-only mode derived from an existing MQTT state topic.
			# No mode_command_topic: the boiler's AUTO program is untouched.
			'mode_state_topic': self.topicRoot + '/' + shortTargetTempTopic,
			'mode_state_template': "{{ 'heat' }}",
			'modes': ['heat'],
			'availability_topic': self.availabilityTopic,
			'payload_available': self.payload_available,
			'payload_not_available': self.payload_not_available,
			'device': self.device
		}
		self.mqtt.publish(discoveryTopic, json.dumps(payload), 1, False)
