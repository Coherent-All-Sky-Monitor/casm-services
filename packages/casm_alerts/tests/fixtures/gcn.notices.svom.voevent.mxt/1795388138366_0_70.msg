<?xml version="1.0" encoding="UTF-8"?>
<voe:VOEvent
  xmlns:voe="http://www.ivoa.net/xml/VOEvent/v2.0"
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
  xsi:schemaLocation="http://www.ivoa.net/xml/VOEvent/v2.0 http://www.ivoa.net/xml/VOEvent/VOEvent-v2.0.xsd"
  role="observation"
  version="2.0"
  ivorn="ivo://org.svom/fsc#sb26112202_mxt-initial_qf4">
  <Who>
    <AuthorIVORN>ivo://org.svom/fsc</AuthorIVORN>
    <Date>2026-11-22T22:55:36+00:00</Date>
    <Author>
      <title>SVOM French Science Center</title>
      <shortName>FSC</shortName>
      <contactName>Henri Louvin</contactName>
      <contactEmail>svom-contact@cea.fr</contactEmail>
    </Author>
  </Who>
  <What>
    <Param name="Packet_Type" value="209" ucd="meta.id"/>
    <Param name="Pkt_Ser_Num" value="1" ucd="meta.id"/>
    <Param name="Instrument" value="MXT" ucd="instr"/>
    <Group name="Svom_Identifiers">
      <Param name="Notice_Level" value="N2m" ucd="meta.id"/>
      <Param name="Burst_Id" value="sb26112202" ucd="meta.id"/>
      <Param name="Alert_Seq_T0" value="2026-11-22T22:46:55.087Z" ucd="time.start"/>
    </Group>
    <Group name="Detection_Info">
      <Param name="SNR" value="255.00" unit="sigma" ucd="stat.snr"/>
      <Param name="Mean_Flux" value="91.51" unit="erg.cm^-2.s^-1" ucd="phot.flux"/>
      <Param name="Flux_Error" value="9.57" unit="erg.cm^-2.s^-1" ucd="phot.flux"/>
    </Group>
    <Group name="Target_Info">
      <Param name="Within_ECLAIRs_R90" value="True" ucd="instr.param"/>
      <Param name="ECLAIRs_Angle" value="2.40" unit="arcmin" ucd="pos.angdistance"/>
      <Param name="Galactic_Lon" value="333.09" unit="deg" ucd="pos.galactic.lon"/>
      <Param name="Galactic_Lat" value="-76.15" unit="deg" ucd="pos.galactic.lat"/>
      <Param name="Moon_Angle" value="63.49" unit="deg" ucd="pos.angdistance"/>
      <Param name="Sun_Angle" value="102.24" unit="deg" ucd="pos.angdistance"/>
    </Group>
    <Group name="Satellite_Info">
      <Param name="Use_VT_Attitude" value="False" ucd="instr.param"/>
      <Param name="Attitude_Ra" value="25.94" unit="deg" ucd="instr.param"/>
      <Param name="Attitude_Dec" value="-6.04" unit="deg" ucd="instr.param"/>
      <Param name="Attitude_Roll" value="130.51" unit="deg" ucd="instr.param"/>
      <Param name="Sat_Longitude" value="-51.17" unit="deg" ucd="pos.earth.lon"/>
      <Param name="Sat_Latitude" value="11.13" unit="deg" ucd="pos.earth.lat"/>
      <Param name="Sat_Altitude" value="612.99" unit="km" ucd="pos.earth.altitude"/>
    </Group>
  </What>
  <WhereWhen>
    <ObsDataLocation>
      <ObservatoryLocation id="GEOLEO"/>
      <ObservationLocation>
        <AstroCoordSystem id="UTC-ICRS-GEO"/>
        <AstroCoords coord_system_id="UTC-ICRS-GEO">
          <Time unit="s">
            <TimeInstant>
              <ISOTime>2026-11-22T22:49:45.058000</ISOTime>
            </TimeInstant>
          </Time>
          <Position2D unit="deg">
            <Name1>RA</Name1>
            <Name2>Dec</Name2>
            <Value2>
              <C1>3.9794</C1>
              <C2>-38.8260</C2>
            </Value2>
            <Error2Radius>0.0081</Error2Radius>
          </Position2D>
        </AstroCoords>
      </ObservationLocation>
    </ObsDataLocation>
  </WhereWhen>
  <How>
    <Description>N2m notice, data from MXT</Description>
    <Reference uri="https://www.svom.eu/en/mxt-microchannel-x-ray-telescope-en/"/>
  </How>
  <Citations>
    <EventIVORN cite="followup">ivo://org.svom/fsc#sb26112202_grm-trigger</EventIVORN>
    <EventIVORN cite="followup">ivo://org.svom/fsc#sb26112202_eclairs-wakeup</EventIVORN>
    <EventIVORN cite="followup">ivo://org.svom/fsc#sb26112202_slewing</EventIVORN>
  </Citations>
</voe:VOEvent>
